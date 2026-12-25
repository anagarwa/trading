"""APPROXIMATE backtest. Signals use real NIFTY candles; option prices are MODELLED
(Black-Scholes with the previous day's India VIX) because Kite lacks expired option data."""
import math, os, sqlite3, sys, time
from datetime import date, datetime, timedelta, time as dtime
import requests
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

def simulate(bars, vol, stop=STOP, target=TARGET, slip=SLIP, charges=CHARGES):
    """One day's trade as a dict, or None."""
    hit = strategy.first_breakout(bars)
    if not hit: return None
    bar, side, high, low = hit
    after = [b for b in bars if b["date"] >= bar["date"] + strategy.BAR]
    if not after: return None
    spot, ts = after[0]["open"], after[0]["date"]
    expiry, step = next_expiry(ts.date()), 50 if side == "CE" else -50
    atm = round(spot / 50) * 50
    for k in range(15):
        strike = atm + k * step
        raw = price(spot, strike, years_left(ts, expiry), vol, side)
        entry = raw * (1 + slip)
        if MIN_PREMIUM <= entry and entry * LOT + charges <= CAPITAL: break
    else:
        return None
    best, worst = ("high", "low") if side == "CE" else ("low", "high")
    out, why = None, "time"
    for b in after:
        t = years_left(b["date"], expiry)
        if price(b[worst], strike, t, vol, side) <= entry * (1 - stop):
            out, why = min(entry * (1 - stop), price(b["open"], strike, t, vol, side)), "stop"; break
        if price(b[best], strike, t, vol, side) >= entry * (1 + target):
            out, why = entry * (1 + target), "target"; break
        out = price(b["close"], strike, t, vol, side)
        if (b["date"] + strategy.BAR).time() >= dtime(15, 10): break
    return {"pnl": (out * (1 - slip) - entry) * LOT - charges, "gross": (out - raw) * LOT,
            "side": side, "why": why, "at": bar["date"].time(), "width": (high - low) / spot}

# Variants are fixed in advance. "trend" is +1/-1: last close above/below its 20-day average.
VARIANTS = {
    "A current":      (lambda t, trend: True, {}),
    "B with trend":   (lambda t, trend: (t["side"] == "CE") == (trend > 0), {}),
    "C before 11:00": (lambda t, trend: t["at"] < dtime(11, 0), {}),
    "D range>0.3%":   (lambda t, trend: t["width"] > 0.003, {}),
    "E stop30/tgt60": (lambda t, trend: True, {"stop": .30, "target": .60}),
    "F trend+early":  (lambda t, trend: (t["side"] == "CE") == (trend > 0) and t["at"] < dtime(11, 0), {}),
}

def run(days, vix, end, keep, params):
    closes, out = [], []
    for day in sorted(days):
        prior = [v["close"] for v in vix if v["date"].date() < day]
        if day < end and prior and len(closes) >= 20:
            trend = 1 if closes[-1] > sum(closes[-20:]) / 20 else -1
            t = simulate(days[day], prior[-1] / 100, **params)
            if t and keep(t, trend): out.append((day, t))
        closes.append(days[day][-1]["close"])
    return out

def stats(trades):
    total = peak = drop = 0
    for _, t in trades:
        total += t["pnl"]; peak = max(peak, total); drop = max(drop, peak - total)
    return len(trades), total / len(trades) if trades else 0, drop

def analyse(days, vix, end):
    valid = sorted(days)
    split = valid[int(len(valid) * 0.6)]          # same date split for every variant
    base = run(days, vix, end, *VARIANTS["A current"])
    lines = [f"ESTIMATE ONLY (modelled option prices, no judge). Capital {CAPITAL}, one lot", "", "Breakdown of current strategy, avg per trade:"]
    mean = lambda xs: sum(xs) / len(xs) if xs else 0
    lines.append(f"before costs {mean([t['gross'] for _, t in base]):.0f}, after {mean([t['pnl'] for _, t in base]):.0f}")
    low = run(days, vix, end, VARIANTS["A current"][0], {"slip": .0025})
    lines.append(f"with 0.25% slippage instead of 1%: {mean([t['pnl'] for _, t in low]):.0f}")
    for field in ("side", "why"):
        for value in sorted({t[field] for _, t in base}):
            part = [t["pnl"] for _, t in base if t[field] == value]
            lines.append(f"{value}: {len(part)} trades, avg {mean(part):.0f}")
    lines += ["", "Variants: trades / avg / worst fall (first 60% | last 40%)"]
    passed = []
    for name, (keep, params) in VARIANTS.items():
        all_ = run(days, vix, end, keep, params)
        a = stats([x for x in all_ if x[0] < split]); b = stats([x for x in all_ if x[0] >= split])
        lines.append(f"{name}: {a[0]}/{a[1]:.0f}/{a[2]:.0f} | {b[0]}/{b[1]:.0f}/{b[2]:.0f}")
        if a[0] >= 50 and b[0] >= 30 and a[1] > 0 and b[1] > 0 and stats(all_)[2] <= 0.3 * CAPITAL:
            passed.append(name)
    lines += ["", f"Pass mark: profit in both periods, 50+/30+ trades, worst fall <= {0.3 * CAPITAL:.0f}.",
              f"Passed: {', '.join(passed) if passed else 'NONE. Do not go live.'}"]
    return "\n".join(lines)

def main():
    from kiteconnect import KiteConnect
    global CAPITAL
    for arg in sys.argv[1:]:
        if arg.startswith("--capital="): CAPITAL = int(arg.split("=")[1])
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

    text = analyse(days, vix, end)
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
