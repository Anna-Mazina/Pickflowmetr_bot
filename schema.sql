PRAGMA journal_mode=WAL;

-- Пользователи и их настройки напоминаний
CREATE TABLE IF NOT EXISTS users (
  user_id      INTEGER PRIMARY KEY,
  tz           TEXT NOT NULL DEFAULT 'Asia/Tbilisi',
  morning_time TEXT NOT NULL DEFAULT '08:00',  -- HH:MM
  evening_time TEXT NOT NULL DEFAULT '20:00'   -- HH:MM
);

-- Измерения пикфлоуметра
CREATE TABLE IF NOT EXISTS measurements (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id    INTEGER NOT NULL,
  ts_utc     TEXT    NOT NULL,  -- ISO UTC timestamp (tz-aware)
  local_date TEXT    NOT NULL,  -- YYYY-MM-DD (локальная дата пользователя)
  daypart    TEXT    NOT NULL,  -- 'morning' | 'evening' | 'manual'
  value      INTEGER NOT NULL,  -- л/мин
  note       TEXT,
  FOREIGN KEY(user_id) REFERENCES users(user_id)
);

-- Ровно одно 'утро' и один 'вечер' на пользователя в день
-- (manual не ограничиваем)
CREATE UNIQUE INDEX IF NOT EXISTS idx_unique_daily_period
ON measurements(user_id, local_date, daypart)
WHERE daypart IN ('morning','evening');

-- Полезные индексы для отчётов
CREATE INDEX IF NOT EXISTS idx_measurements_user_date
  ON measurements(user_id, local_date);

CREATE INDEX IF NOT EXISTS idx_measurements_user_daypart
  ON measurements(user_id, daypart);