"""Opening-range breakout on the NIFTY index. Shared by the bot and the backtester."""
from datetime import time as dtime, timedelta

INDEX_TOKEN, VIX_TOKEN = 256265, 264969          # NIFTY 50, INDIA VIX
RANGE_END, LAST_ENTRY = dtime(9, 30), dtime(14, 45)
BAR = timedelta(minutes=5)

def first_breakout(bars):
    """bars: one day's 5-minute candles. Returns (bar, 'CE'|'PE', high, low) or None."""
    opening = [b for b in bars if b["date"].time() < RANGE_END]
    if len(opening) < 3: return None
    high, low = max(b["high"] for b in opening), min(b["low"] for b in opening)
    for b in bars:
        if b["date"].time() < RANGE_END: continue
        if (b["date"] + BAR).time() > LAST_ENTRY: break
        if b["close"] > high: return b, "CE", high, low
        if b["close"] < low: return b, "PE", high, low
    return None
