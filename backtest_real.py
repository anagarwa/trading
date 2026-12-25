"""Backtest on REAL option candles from ICICIdirect Breeze (no judge, no bid/ask).
Usage: venv-breeze/bin/python backtest_real.py [months=3] [capital=10000] [--background]
Downloads are cached in history.db, so re-runs and longer periods only fetch what is missing."""
import getpass, json, os, sqlite3, subprocess, sys, time, urllib.parse
from datetime import date, datetime, timedelta, time as dtime
import journal, strategy
from backtest import VARIANTS, stats, LOT, STOP, TARGET, CHARGES, SLIP, MIN_PREMIUM

FIRST_TUESDAY_EXPIRY = date(2025, 9, 2)          # weekly expiry moved from Thursday
store = sqlite3.connect("history.db")
store.execute("CREATE TABLE IF NOT EXISTS cache(k TEXT PRIMARY KEY, v TEXT)")
breeze, calls = None, 0

def progress(text, done=0, total=0):
    """Shown on the dashboard."""
    db = journal.connect()
    with db:
        db.execute("CREATE TABLE IF NOT EXISTS state(k TEXT PRIMARY KEY, v TEXT)")
        db.execute("INSERT OR REPLACE INTO state VALUES('backtest', ?)",
                   (json.dumps({"text": text, "done": done, "total": total, "at": time.time(), "requests": calls}),))
    db.close()

def settings():
    env = dict(os.environ)
    for line in open(".env"):
        k, sep, v = line.strip().partition("=")
        if sep and not env.get(k): env[k] = v.strip('"')
    key = env.get("BREEZE_API_KEY") or getpass.getpass("Breeze API key: ")
    secret = env.get("BREEZE_API_SECRET") or getpass.getpass("Breeze secret: ")
    session = env.get("BREEZE_SESSION")
    if not session:
        print("Log in here and copy apisession:\nhttps://api.icicidirect.com/apiuser/login?api_key=" + urllib.parse.quote_plus(key))
        session = input("apisession: ").strip()
    return key, secret, session

def login():
    from breeze_connect import BreezeConnect
    key, secret, session = settings()
    client = BreezeConnect(api_key=key)
    client.generate_session(api_secret=secret, session_token=session)
    return client

def fetch(start, end, **what):
    """5-minute candles between two dates, market hours only. Cached."""
    global calls
    key = json.dumps([str(start), str(end), what], sort_keys=True)
    hit = store.execute("SELECT v FROM cache WHERE k=?", (key,)).fetchone()
    if hit:
        rows = json.loads(hit[0])
    else:
        for attempt in range(3):
            time.sleep(0.65)                     # limit: 100 calls a minute
            res = breeze.get_historical_data_v2(interval="5minute", from_date=f"{start}T09:15:00.000Z",
                                                to_date=f"{end}T15:30:00.000Z", **what)
            calls += 1
            if res.get("Status") == 200: break
            time.sleep(5 * (attempt + 1))
        else:
            raise SystemExit(f"Breeze stopped: {res.get('Error')}. Progress is saved; run again later.")
        rows = [[r["datetime"], float(r["open"]), float(r["high"]), float(r["low"]), float(r["close"])]
                for r in res.get("Success") or []]
        if rows and end < date.today():           # never cache an empty reply
            with store: store.execute("INSERT OR REPLACE INTO cache VALUES(?,?)", (key, json.dumps(rows)))
        if calls % 25 == 0: print(f"  {calls} requests...", flush=True)
    bars = [dict(date=datetime.fromisoformat(t), open=o, high=h, low=l, close=c) for t, o, h, l, c in rows]
    return [b for b in bars if dtime(9, 15) <= b["date"].time() < dtime(15, 30)]

def index_days(start, end):
    days, d = {}, start
    while d <= end:
        stop = min(d + timedelta(days=9), end)
        for b in fetch(d, stop, stock_code="NIFTY", exchange_code="NSE", product_type="cash"):
            days.setdefault(b["date"].date(), {})[b["date"]] = b
        d = stop + timedelta(days=1)
        progress(f"Downloading NIFTY candles, reached {stop}")
    return {day: [bars[t] for t in sorted(bars)] for day, bars in days.items()}

def expiry_after(day, trading_days):
    """Next weekly expiry after `day`; moved earlier when the scheduled day was a holiday."""
    d = day + timedelta(days=1)
    for _ in range(3):
        while d.weekday() != (1 if d >= FIRST_TUESDAY_EXPIRY - timedelta(days=4) else 3):
            d += timedelta(days=1)
        real = d
        while real < date.today() and real not in trading_days: real -= timedelta(days=1)
        if real > day: return real
        d += timedelta(days=1)

def option_day(day, expiry, strike, side):
    return fetch(day, day, stock_code="NIFTY", exchange_code="NFO", product_type="options",
                 expiry_date=f"{expiry}T07:00:00.000Z", right="call" if side == "CE" else "put",
                 strike_price=str(strike))

def simulate(day, bars, trading_days, capital, stop=STOP, target=TARGET, slip=SLIP, charges=CHARGES):
    hit = strategy.first_breakout(bars)
    if not hit: return None
    bar, side, high, low = hit
    after = [b for b in bars if b["date"] >= bar["date"] + strategy.BAR]
    expiry = expiry_after(day, trading_days)
    if not after or not expiry: return None
    spot, when = after[0]["open"], after[0]["date"]
    atm, step = round(spot / 50) * 50, 50 if side == "CE" else -50
    for k in range(15):
        candles = [c for c in option_day(day, expiry, atm + k * step, side) if c["date"] >= when]
        if not candles or candles[0]["date"] != when: return "missing"
        raw = candles[0]["open"]
        entry = raw * (1 + slip)
        if entry < MIN_PREMIUM: return None
        if entry * LOT + charges <= capital: break
    else:
        return None
    why = "time"
    for c in candles:
        if c["low"] <= entry * (1 - stop): out, why = min(entry * (1 - stop), c["open"]), "stop"; break
        if c["high"] >= entry * (1 + target): out, why = entry * (1 + target), "target"; break
        out = c["close"]
        if (c["date"] + strategy.BAR).time() >= dtime(15, 10): break
    return {"pnl": (out * (1 - slip) - entry) * LOT - charges, "gross": (out - raw) * LOT,
            "side": side, "why": why, "at": bar["date"].time(), "width": (high - low) / spot}

def run(days, start, capital, keep, params, show=False):
    closes, out, missing = [], [], 0
    ordered = sorted(days)
    for i, day in enumerate(ordered):
        if show and i % 5 == 0: progress(f"Testing {day}", i, len(ordered))
        if start <= day < date.today() and len(closes) >= 20:
            t = simulate(day, days[day], set(days), capital, **params)
            trend = 1 if closes[-1] > sum(closes[-20:]) / 20 else -1
            if t == "missing": missing += 1
            elif t and keep(t, trend): out.append((day, t))
        closes.append(days[day][-1]["close"])
    return out, missing

def report(days, start, months, capital):
    mean = lambda xs: sum(xs) / len(xs) if xs else 0
    base, missing = run(days, start, capital, *VARIANTS["A current"], show=True)
    lines = [f"REAL option prices, {months} months, capital {capital}, one {LOT}-unit lot",
             f"Days skipped for missing data: {missing}", "",
             f"Current strategy: {len(base)} trades, avg before costs {mean([t['gross'] for _, t in base]):.0f}, "
             f"after {mean([t['pnl'] for _, t in base]):.0f}"]
    for field in ("side", "why"):
        for value in sorted({t[field] for _, t in base}):
            part = [t["pnl"] for _, t in base if t[field] == value]
            lines.append(f"{value}: {len(part)} trades, avg {mean(part):.0f}")
    long = months >= 24
    lines += ["", "Variants: trades / avg / worst fall" + (" (oldest | middle | newest third)" if long else "")]
    ordered = sorted(d for d in days if d >= start)
    cuts = [ordered[len(ordered) // 3], ordered[2 * len(ordered) // 3]]
    passed = []
    for name, (keep, params) in VARIANTS.items():
        progress(f"Comparing variant {name}")
        trades, _ = run(days, start, capital, keep, params)
        if not long:
            n, avg, drop = stats(trades)
            lines.append(f"{name}: {n}/{avg:.0f}/{drop:.0f}")
            continue
        parts = [stats([x for x in trades if x[0] < cuts[0]]), stats([x for x in trades if cuts[0] <= x[0] < cuts[1]]),
                 stats([x for x in trades if x[0] >= cuts[1]])]
        lines.append(f"{name}: " + " | ".join(f"{n}/{a:.0f}/{d:.0f}" for n, a, d in parts))
        if all(n >= 30 and a > 0 for n, a, _ in parts) and stats(trades)[2] <= 0.3 * capital: passed.append(name)
    lines += ["", f"Passed: {', '.join(passed) or 'NONE. Do not go live.'}" if long
              else "PREVIEW ONLY: too few trades to pass or fail anything."]
    return "\n".join(lines)

def main():
    global breeze
    args = [a for a in sys.argv[1:] if a != "--background"]
    months = int(args[0]) if args else 3
    capital = int(args[1]) if len(args) > 1 else 10_000
    if "--background" in sys.argv:
        key, secret, session = settings()        # ask here, then detach
        env = dict(os.environ, BREEZE_API_KEY=key, BREEZE_API_SECRET=secret, BREEZE_SESSION=session)
        with open("backtest.log", "w") as out:
            subprocess.Popen([sys.executable, os.path.abspath(__file__), *args], env=env, stdout=out,
                             stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
        print("Running in the background. Watch the dashboard, or: tail -f backtest.log")
        return
    try:
        progress("Starting")
        breeze = login()
        end = date.today() - timedelta(days=1)
        start = end - timedelta(days=round(months * 30.4))
        days = index_days(start - timedelta(days=45), end)    # 45 extra days warm up the trend filter
        if len([d for d in days if d >= start]) < 10:
            raise SystemExit(f"Only {len(days)} days of NIFTY data came back. Paste this message in the chat.")
        text = report(days, start, months, capital)
        print("\n" + text + f"\n({calls} requests used)")
        journal.log(journal.connect(), "backtest", text)
        progress(f"Finished: {months} months, capital {capital}. Result is in the Activity log.", 1, 1)
    except BaseException as ex:
        progress(f"Stopped: {type(ex).__name__}. See backtest.log; saved data is kept.")
        raise

if __name__ == "__main__":
    main()
