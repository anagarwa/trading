"""Pre-market note from Yahoo Finance (unofficial). Information only: no trading rule uses it."""
import time
from urllib.parse import quote
import requests

GROUPS = {
    "US (last close)": {"S&P 500": "^GSPC", "Nasdaq": "^IXIC"},
    "Japan now": {"Nikkei": "^N225", "Toyota (auto)": "7203.T", "Tokyo Electron (chips)": "8035.T"},
    "Korea now": {"KOSPI": "^KS11", "Samsung (tech)": "005930.KS", "Hyundai (auto)": "005380.KS"},
    "Other": {"Brent crude": "BZ=F", "USD/INR": "INR=X"},
}

def change(symbol, live):
    r = requests.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(symbol)}",
                     params={"range": "1d", "interval": "5m"}, headers={"User-Agent": "Mozilla/5.0"}, timeout=5)
    r.raise_for_status()
    meta = r.json()["chart"]["result"][0]["meta"]
    pct = (meta["regularMarketPrice"] / meta["chartPreviousClose"] - 1) * 100
    old = live and time.time() - meta["regularMarketTime"] > 3600
    return f"{pct:+.1f}%" + (" (old)" if old else "")

def note():
    lines, failed = ["Pre-market read (information only)"], 0
    for group, symbols in GROUPS.items():
        parts = []
        for name, symbol in symbols.items():
            try:
                if failed >= 3: raise RuntimeError("source down")      # do not stall the bot
                parts.append(f"{name} {change(symbol, 'now' in group)}")
            except Exception:
                failed += 1
                parts.append(f"{name} n/a")
        lines.append(f"{group}: " + ", ".join(parts))
    return "\n".join(lines)
