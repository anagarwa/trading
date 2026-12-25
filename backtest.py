"""APPROXIMATE backtest. Signals use real NIFTY candles; option prices are MODELLED
(Black-Scholes with the previous day's India VIX) because Kite lacks expired option data."""
import math, os, sqlite3, sys, time
from datetime import date, datetime, timedelta, time as dtime
import requests
from kiteconnect import KiteConnect
import journal, strategy

CAPITAL, LOT, STOP, TARGET, CHARGES, SLIP, MIN_PREMIUM = 10_000, 65, .20, .30, 60, .01, 40

def price(spot, strike, years, vol, side, r=0.065):
    d1 = (math.log(spot / strike) + (r + vol * vol / 2) * years) / (vol * math.sqrt(years))
    d2 = d1 - vol * math.sqrt(years)
    n = lambda x: 0.5 * (1 + math.erf(x / math.sqrt(2)))
    call = spot * n(d1) - strike * math.exp(-r * years) * n(d2)
    return call if side == "CE" else call - spot + strike * math.exp(-r * years)

def next_expiry(day):            # assumes Tuesday weekly expiry; ignores holidays and older weekdays
    return day + timedelta(days=(1 - day.weekday()) % 7 or 7)

def years_left(ts, expiry):
    end = datetime.combine(expiry, dtime(15, 30), ts.tzinfo)
    return (end - ts).total_seconds() / (365 * 86400)

def simulate(bars, vol):
    hit = strategy.first_breakout(bars)
    if not hit: return None
    bar, side, _, _ = hit
    after = [b for b in bars if b["date"] >= bar["date"] + strategy.BAR]
    if not after: return None
    spot, ts = after[0]["open"], after[0]["date"]
    expiry, step = next_expiry(ts.date()), 50 if side == "CE" else -50
    atm = round(spot / 50) * 50
    for k in range(15):
        strike = atm + k * step
        entry = price(spot, strike, years_left(ts, expiry), vol, side) * (1 + SLIP)
        if MIN_PREMIUM <= entry and entry * LOT + CHARGES <= CAPITAL: break
    else:
        return None
    best, worst = ("high", "low") if side == "CE" else ("low", "high")
    out = None
    for b in after:
        t = years_left(b["date"], expiry)
        if price(b[worst], strike, t, vol, side) <= entry * (1 - STOP):
            out = min(entry * (1 - STOP), price(b["open"], strike, t, vol, side)); break
        if price(b[best], strike, t, vol, side) >= entry * (1 + TARGET):
            out = entry * (1 + TARGET); break
        out = price(b["close"], strike, t, vol, side)
        if (b["date"] + strategy.BAR).time() >= dtime(15, 10): break
    return (out * (1 - SLIP) - entry) * LOT - CHARGES

def report(name, pnls):
    if not pnls: return f"{name}: no trades"
    total = peak = drop = 0
    for p in pnls:
        total += p; peak = max(peak, total); drop = max(drop, peak - total)
    wins = sum(p > 0 for p in pnls)
    return (f"{name}: {len(pnls)} trades, win {100*wins/len(pnls):.0f}%, total {total:.0f}, "
            f"avg {total/len(pnls):.0f}, max drawdown {drop:.0f}")

def main():
    env = dict(os.environ)
    if os.path.exists(".env"):
        for line in open(".env"):
            k, sep, v = line.strip().partition("=")
            if sep: env.setdefault(k, v.strip('"'))
    kite = KiteConnect(api_key=env["KITE_API_KEY"])
    kite.set_access_token(sqlite3.connect("trades.db").execute("SELECT v FROM state WHERE k='token'").fetchone()[0])

    end, start = date.today(), date.today() - timedelta(days=730)
    bars, d = [], start
    while d <= end:
        bars += kite.historical_data(strategy.INDEX_TOKEN, d, min(d + timedelta(days=89), end), "5minute")
        d += timedelta(days=90); time.sleep(0.4)
    vix = kite.historical_data(strategy.VIX_TOKEN, start - timedelta(days=10), end, "day")
    days = {}
    for b in bars: days.setdefault(b["date"].date(), []).append(b)

    results = []
    for day in sorted(days):
        prior = [v["close"] for v in vix if v["date"].date() < day]
        if day < end and prior:
            pnl = simulate(days[day], prior[-1] / 100)
            if pnl is not None: results.append((day, pnl))
    cut = int(len(results) * 0.6)
    running, halt = 0, "never"
    for day, p in results:
        running += p
        if running <= -3000: halt = str(day); break
    text = "\n".join(["ESTIMATE ONLY (modelled option prices, no judge)",
                      report("All", [p for _, p in results]),
                      report("First 60%", [p for _, p in results[:cut]]),
                      report("Last 40%", [p for _, p in results[cut:]]),
                      f"3000 loss stop would have hit: {halt}"])
    print(text)
    journal.log(journal.connect(), "backtest", text)
    if "--notify" in sys.argv:
        requests.post(f"https://api.telegram.org/bot{env['TELEGRAM_TOKEN']}/sendMessage",
                      json={"chat_id": env["TELEGRAM_CHAT_ID"], "text": text}, timeout=10)

if __name__ == "__main__":
    try:
        main()
    except Exception as ex:
        if "--notify" in sys.argv:
            requests.post(f"https://api.telegram.org/bot{os.environ['TELEGRAM_TOKEN']}/sendMessage",
                          json={"chat_id": os.environ["TELEGRAM_CHAT_ID"], "text": f"Backtest failed: {type(ex).__name__}"}, timeout=10)
        raise
