import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Optional, List

DB_PATH = Path("data.db")

def get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    """Создаёт таблицы и индексы по schema.sql, если их ещё нет."""
    schema_path = Path(__file__).parent / "schema.sql"
    with open(schema_path, "r", encoding="utf-8") as f:
        schema = f.read()
    with closing(get_conn()) as conn, conn:
        conn.executescript(schema)

# -----------------------------
# Users
# -----------------------------
def upsert_user(user_id: int, tz: str = "Asia/Tbilisi",
                morning: str = "08:00", evening: str = "20:00"):
    with closing(get_conn()) as conn, conn:
        conn.execute("""
            INSERT INTO users(user_id, tz, morning_time, evening_time)
            VALUES(?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                tz = excluded.tz,
                morning_time = excluded.morning_time,
                evening_time = excluded.evening_time
        """, (user_id, tz, morning, evening))

def get_user(user_id: int) -> Optional[sqlite3.Row]:
    with closing(get_conn()) as conn:
        cur = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,))
        return cur.fetchone()

def set_times(user_id: int, morning: str, evening: str):
    with closing(get_conn()) as conn, conn:
        conn.execute("""
            UPDATE users
               SET morning_time = ?, evening_time = ?
             WHERE user_id = ?
        """, (morning, evening, user_id))

def set_tz(user_id: int, tz: str):
    with closing(get_conn()) as conn, conn:
        conn.execute("""
            UPDATE users
               SET tz = ?
             WHERE user_id = ?
        """, (tz, user_id))

def list_users() -> List[sqlite3.Row]:
    with closing(get_conn()) as conn:
        cur = conn.execute("SELECT * FROM users")
        return cur.fetchall()

# -----------------------------
# Measurements
# -----------------------------
def add_measure(user_id: int, ts_utc: str, local_date: str,
                daypart: str, value: int, note: Optional[str]):
    """
    Для 'morning'/'evening' держим уникальность (user_id, local_date, daypart):
      - пробуем INSERT; при конфликте уникальности обновляем запись.
    Для 'manual' всегда добавляем новую строку.
    """
    with closing(get_conn()) as conn, conn:
        if daypart in ("morning", "evening"):
            try:
                conn.execute("""
                    INSERT INTO measurements(user_id, ts_utc, local_date, daypart, value, note)
                    VALUES(?, ?, ?, ?, ?, ?)
                """, (user_id, ts_utc, local_date, daypart, value, note))
            except sqlite3.IntegrityError:
                conn.execute("""
                    UPDATE measurements
                       SET ts_utc = ?, value = ?, note = ?
                     WHERE user_id = ? AND local_date = ? AND daypart = ?
                """, (ts_utc, value, note, user_id, local_date, daypart))
        else:
            conn.execute("""
                INSERT INTO measurements(user_id, ts_utc, local_date, daypart, value, note)
                VALUES(?, ?, ?, ?, ?, ?)
            """, (user_id, ts_utc, local_date, daypart, value, note))

def get_measurements(user_id: int, date_from: str, date_to: str) -> List[sqlite3.Row]:
    with closing(get_conn()) as conn:
        cur = conn.execute("""
            SELECT local_date, daypart, value, COALESCE(note,'') AS note
              FROM measurements
             WHERE user_id = ?
               AND local_date >= ?
               AND local_date <= ?
             ORDER BY local_date ASC,
                      CASE daypart
                        WHEN 'morning' THEN 0
                        WHEN 'evening' THEN 1
                        ELSE 2
                      END
        """, (user_id, date_from, date_to))
        return cur.fetchall()