"""SQLite storage. One car per user in the MVP."""
import json
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,              -- Telegram user id
    created_at TEXT NOT NULL,
    premium_until TEXT,
    ai_month TEXT,
    ai_used INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS cars (
    user_id INTEGER PRIMARY KEY REFERENCES users(id),
    brand TEXT NOT NULL,
    model TEXT NOT NULL,
    year INTEGER,
    fuel TEXT,
    gearbox TEXT,
    mileage INTEGER NOT NULL,
    mileage_date TEXT NOT NULL,
    city TEXT,
    lat REAL,
    lon REAL
);
CREATE TABLE IF NOT EXISTS mileage_history (
    user_id INTEGER NOT NULL,
    mileage INTEGER NOT NULL,
    date TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS service_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    item_key TEXT NOT NULL,
    mileage INTEGER,
    date TEXT NOT NULL,
    note TEXT
);
CREATE TABLE IF NOT EXISTS reminders_sent (
    user_id INTEGER NOT NULL,
    key TEXT NOT NULL,
    sent_at TEXT NOT NULL,
    PRIMARY KEY (user_id, key)
);
CREATE TABLE IF NOT EXISTS ai_usage (
    user_id INTEGER NOT NULL,            -- 0 for system calls (maintenance schedule)
    at TEXT NOT NULL,
    kind TEXT NOT NULL,                  -- question | followup | offtopic | schedule
    tokens_in INTEGER NOT NULL,
    tokens_out INTEGER NOT NULL,
    cost_rub REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS cache (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    expires_at TEXT NOT NULL
);
"""

_conn: sqlite3.Connection | None = None


def connect(path: Path) -> sqlite3.Connection:
    global _conn
    path.parent.mkdir(parents=True, exist_ok=True)
    _conn = sqlite3.connect(path, check_same_thread=False)
    _conn.row_factory = sqlite3.Row
    _conn.executescript(SCHEMA)
    _conn.commit()
    return _conn


def conn() -> sqlite3.Connection:
    assert _conn is not None, "db.connect() was not called"
    return _conn


def today() -> str:
    return date.today().isoformat()


# --- users ---------------------------------------------------------------

def ensure_user(user_id: int) -> None:
    conn().execute(
        "INSERT OR IGNORE INTO users (id, created_at) VALUES (?, ?)",
        (user_id, datetime.now().isoformat(timespec="seconds")),
    )
    conn().commit()


def is_premium(user_id: int) -> bool:
    row = conn().execute("SELECT premium_until FROM users WHERE id = ?", (user_id,)).fetchone()
    return bool(row and row["premium_until"] and row["premium_until"] >= today())


def premium_until(user_id: int) -> str | None:
    row = conn().execute("SELECT premium_until FROM users WHERE id = ?", (user_id,)).fetchone()
    return row["premium_until"] if row else None


def extend_premium(user_id: int, days: int) -> str:
    current = premium_until(user_id)
    start = max(date.fromisoformat(current), date.today()) if current else date.today()
    until = (start + timedelta(days=days)).isoformat()
    conn().execute("UPDATE users SET premium_until = ? WHERE id = ?", (until, user_id))
    conn().commit()
    return until


def ai_quota_use(user_id: int, limit: int) -> int | None:
    """Spend one AI question. Returns questions left, or None if the limit is reached."""
    month = date.today().strftime("%Y-%m")
    row = conn().execute("SELECT ai_month, ai_used FROM users WHERE id = ?", (user_id,)).fetchone()
    used = row["ai_used"] if row and row["ai_month"] == month else 0
    if used >= limit:
        return None
    conn().execute("UPDATE users SET ai_month = ?, ai_used = ? WHERE id = ?", (month, used + 1, user_id))
    conn().commit()
    return limit - used - 1


def ai_quota_refund(user_id: int) -> None:
    conn().execute("UPDATE users SET ai_used = MAX(ai_used - 1, 0) WHERE id = ?", (user_id,))
    conn().commit()


def ai_month_left(user_id: int, limit: int) -> int:
    month = date.today().strftime("%Y-%m")
    row = conn().execute("SELECT ai_month, ai_used FROM users WHERE id = ?", (user_id,)).fetchone()
    used = row["ai_used"] if row and row["ai_month"] == month else 0
    return max(limit - used, 0)


def log_ai_usage(user_id: int, kind: str, tokens_in: int, tokens_out: int, cost_rub: float) -> None:
    conn().execute(
        "INSERT INTO ai_usage (user_id, at, kind, tokens_in, tokens_out, cost_rub) VALUES (?, ?, ?, ?, ?, ?)",
        (user_id, datetime.now().isoformat(timespec="seconds"), kind, tokens_in, tokens_out, cost_rub),
    )
    conn().commit()


def relabel_last_usage(user_id: int, kind: str) -> None:
    conn().execute(
        """UPDATE ai_usage SET kind = ? WHERE rowid = (
               SELECT rowid FROM ai_usage WHERE user_id = ? ORDER BY rowid DESC LIMIT 1)""",
        (kind, user_id),
    )
    conn().commit()


def ai_questions_today(user_id: int) -> int:
    row = conn().execute(
        "SELECT COUNT(*) AS n FROM ai_usage WHERE user_id = ? AND kind = 'question' AND at >= ?",
        (user_id, today()),
    ).fetchone()
    return row["n"]


def ai_month_cost() -> float:
    row = conn().execute(
        "SELECT COALESCE(SUM(cost_rub), 0) AS s FROM ai_usage WHERE at >= ?",
        (date.today().replace(day=1).isoformat(),),
    ).fetchone()
    return float(row["s"])


def ai_top_users(limit: int = 10) -> list[dict]:
    rows = conn().execute(
        """SELECT user_id, COUNT(*) AS calls, SUM(cost_rub) AS cost FROM ai_usage
           WHERE at >= ? GROUP BY user_id ORDER BY cost DESC LIMIT ?""",
        (date.today().replace(day=1).isoformat(), limit),
    ).fetchall()
    return [dict(r) for r in rows]


# --- cars ----------------------------------------------------------------

def save_car(user_id: int, car: dict) -> None:
    conn().execute(
        """INSERT OR REPLACE INTO cars
           (user_id, brand, model, year, fuel, gearbox, mileage, mileage_date, city, lat, lon)
           VALUES (:user_id, :brand, :model, :year, :fuel, :gearbox, :mileage, :mileage_date, :city, :lat, :lon)""",
        {"user_id": user_id, "mileage_date": today(), "lat": None, "lon": None, **car},
    )
    conn().execute("DELETE FROM mileage_history WHERE user_id = ?", (user_id,))
    conn().execute(
        "INSERT INTO mileage_history (user_id, mileage, date) VALUES (?, ?, ?)",
        (user_id, car["mileage"], today()),
    )
    conn().commit()


def get_car(user_id: int) -> dict | None:
    row = conn().execute("SELECT * FROM cars WHERE user_id = ?", (user_id,)).fetchone()
    return dict(row) if row else None


def all_cars() -> list[dict]:
    return [dict(r) for r in conn().execute("SELECT * FROM cars").fetchall()]


def update_mileage(user_id: int, mileage: int) -> None:
    conn().execute(
        "UPDATE cars SET mileage = ?, mileage_date = ? WHERE user_id = ?", (mileage, today(), user_id)
    )
    conn().execute(
        "INSERT INTO mileage_history (user_id, mileage, date) VALUES (?, ?, ?)", (user_id, mileage, today())
    )
    conn().commit()


def correct_mileage(user_id: int, mileage: int) -> None:
    """Fix a mistyped (too high) mileage: drop history above the corrected value."""
    conn().execute("DELETE FROM mileage_history WHERE user_id = ? AND mileage > ?", (user_id, mileage))
    conn().commit()
    update_mileage(user_id, mileage)


def set_location(user_id: int, lat: float, lon: float, city: str | None = None) -> None:
    if city:
        conn().execute("UPDATE cars SET lat = ?, lon = ?, city = ? WHERE user_id = ?", (lat, lon, city, user_id))
    else:
        conn().execute("UPDATE cars SET lat = ?, lon = ? WHERE user_id = ?", (lat, lon, user_id))
    conn().commit()


def mileage_history(user_id: int) -> list[tuple[str, int]]:
    rows = conn().execute(
        "SELECT date, mileage FROM mileage_history WHERE user_id = ? ORDER BY date", (user_id,)
    ).fetchall()
    return [(r["date"], r["mileage"]) for r in rows]


# --- service log ---------------------------------------------------------

def add_log(user_id: int, item_key: str, mileage: int | None, on: str | None = None, note: str | None = None) -> None:
    conn().execute(
        "INSERT INTO service_log (user_id, item_key, mileage, date, note) VALUES (?, ?, ?, ?, ?)",
        (user_id, item_key, mileage, on or today(), note),
    )
    conn().commit()


def last_log(user_id: int) -> dict[str, dict]:
    """Latest record per item: {item_key: {"mileage": ..., "date": ...}}."""
    rows = conn().execute(
        """SELECT item_key, mileage, date FROM service_log WHERE user_id = ?
           ORDER BY date, id""",
        (user_id,),
    ).fetchall()
    return {r["item_key"]: {"mileage": r["mileage"], "date": r["date"]} for r in rows}


def recent_log(user_id: int, limit: int = 10) -> list[dict]:
    rows = conn().execute(
        "SELECT item_key, mileage, date, note FROM service_log WHERE user_id = ? ORDER BY date DESC, id DESC LIMIT ?",
        (user_id, limit),
    ).fetchall()
    return [dict(r) for r in rows]


# --- reminders -----------------------------------------------------------

def reminder_due(user_id: int, key: str, every_days: int) -> bool:
    row = conn().execute(
        "SELECT sent_at FROM reminders_sent WHERE user_id = ? AND key = ?", (user_id, key)
    ).fetchone()
    if not row:
        return True
    return date.fromisoformat(row["sent_at"]) + timedelta(days=every_days) <= date.today()


def mark_reminded(user_id: int, key: str) -> None:
    conn().execute(
        "INSERT OR REPLACE INTO reminders_sent (user_id, key, sent_at) VALUES (?, ?, ?)", (user_id, key, today())
    )
    conn().commit()


# --- cache ---------------------------------------------------------------

def cache_get(key: str, allow_stale: bool = False):
    row = conn().execute("SELECT value, expires_at FROM cache WHERE key = ?", (key,)).fetchone()
    if not row or (not allow_stale and row["expires_at"] < datetime.now().isoformat()):
        return None
    return json.loads(row["value"])


def cache_set(key: str, value, ttl_days: int) -> None:
    expires = (datetime.now() + timedelta(days=ttl_days)).isoformat()
    conn().execute(
        "INSERT OR REPLACE INTO cache (key, value, expires_at) VALUES (?, ?, ?)",
        (key, json.dumps(value, ensure_ascii=False), expires),
    )
    conn().commit()
