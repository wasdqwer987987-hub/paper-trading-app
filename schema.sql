CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY,
  username TEXT NOT NULL UNIQUE,
  password_hash TEXT NOT NULL,
  password_salt TEXT NOT NULL,
  totp_secret TEXT NOT NULL,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
  token TEXT PRIMARY KEY,
  user_id INTEGER NOT NULL,
  mfa_ok INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL,
  expires_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS login_events (
  id INTEGER PRIMARY KEY,
  username TEXT NOT NULL,
  success INTEGER NOT NULL,
  detail TEXT NOT NULL,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS orders (
  id INTEGER PRIMARY KEY,
  alpaca_order_id TEXT,
  symbol TEXT NOT NULL,
  side TEXT NOT NULL,
  qty TEXT,
  notional TEXT,
  order_type TEXT NOT NULL,
  status TEXT,
  filled_avg_price TEXT,
  submitted_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS account_snapshots (
  id INTEGER PRIMARY KEY,
  captured_at TEXT NOT NULL,
  cash TEXT,
  equity TEXT,
  buying_power TEXT,
  last_equity TEXT
);

CREATE TABLE IF NOT EXISTS pnl_records (
  id INTEGER PRIMARY KEY,
  captured_at TEXT NOT NULL,
  equity TEXT,
  last_equity TEXT,
  pnl TEXT
);

CREATE TABLE IF NOT EXISTS strategy_signals (
  id INTEGER PRIMARY KEY,
  strategy TEXT NOT NULL,
  signal TEXT NOT NULL,
  detail TEXT,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS version_updates (
  id INTEGER PRIMARY KEY,
  version TEXT NOT NULL,
  deployed_at TEXT NOT NULL,
  note TEXT NOT NULL
);
