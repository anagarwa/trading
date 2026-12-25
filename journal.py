"""Permanent activity log and daily NIFTY candles, stored in trades.db."""
import os, sqlite3
from datetime import datetime
from zoneinfo import ZoneInfo

SECRETS = ("KITE_API_KEY", "KITE_API_SECRET", "TELEGRAM_TOKEN", "DASHBOARD_PASSWORD")

def connect():
    db = sqlite3.connect("trades.db", timeout=10)
    db.row_factory = sqlite3.Row
    db.executescript("""
    PRAGMA journal_mode=WAL;
    CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, day TEXT, time TEXT, kind TEXT, message TEXT);
    CREATE INDEX IF NOT EXISTS events_day ON events(day);
    CREATE TABLE IF NOT EXISTS candles(ts TEXT PRIMARY KEY, day TEXT, open REAL, high REAL, low REAL, close REAL);""")
    return db

def redact(text):
    for name in SECRETS:
        value = os.environ.get(name)
        if value: text = text.replace(value, "***")
    return text

def log(db, kind, message):
    t = datetime.now(ZoneInfo("Asia/Kolkata"))
    with db:
        db.execute("INSERT INTO events(day,time,kind,message) VALUES(?,?,?,?)",
                   (t.date().isoformat(), t.strftime("%H:%M:%S"), kind, redact(str(message))[:4000]))

def save_candles(db, bars):
    with db:
        db.executemany("INSERT OR REPLACE INTO candles VALUES(?,?,?,?,?,?)",
                       [(b["date"].isoformat(), b["date"].date().isoformat(),
                         b["open"], b["high"], b["low"], b["close"]) for b in bars])
