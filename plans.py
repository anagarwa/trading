"""Three independent PAPER plans, each with its own capital and limits. No real orders."""
import json, time
from datetime import time as dtime
import journal, strategy

CAPITAL, MAX_LOSS = 10_000, 3_000                  # per plan
LAST_ENTRY, SQUARE_OFF = dtime(14, 45), dtime(15, 10)
NAMES = {"F": "Option buying", "S": "Hedged spread", "E": "Stock intraday"}
# Nifty 50 as of December 2026 (changes at index reviews)
STOCKS = """ADANIENT ADANIPORTS APOLLOHOSP ASIANPAINT AXISBANK BSE BAJAJ-AUTO BAJFINANCE BAJAJFINSV BEL
BHARTIARTL CIPLA COALINDIA DRREDDY EICHERMOT ETERNAL GRASIM HCLTECH HDFCBANK HDFCLIFE HINDALCO HINDUNILVR
ICICIBANK ITC INFY INDIGO JSWSTEEL JIOFIN KOTAKBANK LT M&M MARUTI MAXHEALTH NTPC NESTLEIND ONGC POWERGRID
RELIANCE SBILIFE SHRIRAMFIN SBIN SUNPHARMA TCS TATACONSUM TMPV TATASTEEL TECHM TITAN TRENT ULTRACEMCO""".split()
b = None                                            # the bot module
tokens = {}

def init(bot):
    global b
    b = bot
    have = {r["name"] for r in b.db.execute("PRAGMA table_info(trades)")}
    for column in ("plan TEXT", "legs TEXT", "approved INT"):
        if column.split()[0] not in have: b.db.execute(f"ALTER TABLE trades ADD COLUMN {column}")

def total(plan):
    return b.db.execute("SELECT COALESCE(SUM(pnl),0) s FROM trades WHERE plan=? AND approved=1", (plan,)).fetchone()["s"]

def open_trades():
    return b.db.execute("SELECT * FROM trades WHERE status='OPEN' AND plan IS NOT NULL").fetchall()

def prices(legs, closing=False):
    """Fill price per leg from the order book: buys pay the ask, sells receive the bid."""
    quotes = b.kite.quote([l["key"] for l in legs])
    out = []
    for l in legs:
        q = quotes[l["key"]]
        ts = q.get("timestamp")
        if not ts or (b.now().replace(tzinfo=None) - ts).total_seconds() > 60:
            raise RuntimeError(f"stale price for {l['key']}")
        buying = (l["sign"] > 0) != closing
        price = q["depth"]["sell" if buying else "buy"][0]["price"]
        if not price: raise RuntimeError(f"no {'seller' if buying else 'buyer'} for {l['key']}")
        out.append(price)
    return out

def gross(legs, now_prices):
    return sum(l["sign"] * (p - l["entry"]) * l["qty"] for l, p in zip(legs, now_prices))

def charges(plan, legs):
    if plan == "E": return 10 + 0.001 * legs[0]["entry"] * legs[0]["qty"]
    return 60 * len(legs)

def plan_terms(plan, legs, fill):
    """(capital needed, stop in rupees, target in rupees, net price per unit)."""
    qty = legs[0]["qty"]
    if plan == "F":
        cost = fill[0] * qty
        return cost, 0.20 * cost, 0.30 * cost, fill[0]
    if plan == "E":
        cost = fill[0] * qty
        return cost, 0.01 * cost, 0.02 * cost, fill[0]
    credit = sum(-l["sign"] * p for l, p in zip(legs, fill))
    width = abs(int(legs[0]["strike"]) - int(legs[1]["strike"]))
    return (width - credit) * qty, credit * qty, 0.5 * credit * qty, credit

def risk_check(plan, legs, fill):
    if b.get(f"halted_{plan}"): return "plan halted at its loss limit"
    if b.get("paused"): return "paused"
    t = b.now()
    if t.weekday() > 4 or not strategy.RANGE_END < t.time() <= dtime(14, 50): return "outside entry hours"
    cost, stop, _, net = plan_terms(plan, legs, fill)
    fee = charges(plan, [dict(l, entry=p) for l, p in zip(legs, fill)])
    if plan == "S" and net < 10: return f"credit {net:.1f} too small"
    if plan == "F" and net < 40: return "premium below 40"
    if cost + fee > CAPITAL + min(total(plan), 0): return f"needs {cost:.0f}, over plan capital"
    if -total(plan) + stop + fee > MAX_LOSS: return "stop would breach the plan loss limit"
    return None

def take(plan, legs, label, context):
    """Risk check, judge, paper fill. A judge rejection is still tracked as a shadow trade."""
    fill = prices(legs)
    why = risk_check(plan, legs, fill)
    if why:
        b.log("option", f"[{plan}] {label}: rejected, {why}")
        return False
    b.put(f"signal_{plan}", b.today())                     # one judged signal per plan per day
    cost, stop, target, net = plan_terms(plan, legs, fill)
    ok, reason = b.judge({"plan": NAMES[plan], "trade": label, "net_price": round(net, 2), "quantity": legs[0]["qty"],
                          "capital_needed": round(cost), "stop_rupees": round(stop), "target_rupees": round(target),
                          "time": b.now().isoformat(), **context})
    fill = prices(legs)
    why = risk_check(plan, legs, fill)
    if why: return b.say(f"[{plan}] Price or limits changed while judging: {why}. No trade.") or True
    for l, p in zip(legs, fill): l["entry"] = p
    cost, stop, target, net = plan_terms(plan, legs, fill)
    with b.db:
        b.db.execute("INSERT INTO trades(day,plan,symbol,qty,entry,stop,target,status,reason,legs,approved) "
                     "VALUES(?,?,?,?,?,?,?,'OPEN',?,?,?)", (b.today(), plan, label, legs[0]["qty"], round(net, 2),
                     round(stop), round(target), reason, json.dumps(legs), int(ok)))
    b.say(f"[{plan} {NAMES[plan]}] Judge {'APPROVED' if ok else 'REJECTED (tracked as shadow, not counted)'}: "
          f"{label} @ {net:.2f}. {reason}")
    return True

def nifty_options(side):
    rows = [i for i in b.kite.instruments("NFO") if i["name"] == "NIFTY"
            and i["instrument_type"] == side and i["expiry"] > b.now().date()]
    expiry = min(i["expiry"] for i in rows)
    return {int(i["strike"]): i for i in rows if i["expiry"] == expiry}

def leg(row, sign, qty=None):
    return {"key": f"NFO:{row['tradingsymbol']}", "sign": sign, "qty": qty or row["lot_size"],
            "strike": int(row["strike"]), "entry": 0}

def enter_nifty(plan, side, spot, context):
    atm = round(spot / 50) * 50
    if plan == "F":                                   # buy, nearest the money that fits
        chain, step = nifty_options(side), 50 if side == "CE" else -50
        for k in range(12):
            row = chain.get(atm + k * step)
            if row and take(plan, [leg(row, 1)], f"BUY {row['tradingsymbol']}", context): return
    else:                                             # sell the other side, hedged 100 points out
        other = "PE" if side == "CE" else "CE"
        chain, direction = nifty_options(other), 1 if other == "CE" else -1
        for out in (100, 150, 200, 250):
            short, long = chain.get(atm + direction * out), chain.get(atm + direction * (out + 100))
            if short and long and take(plan, [leg(short, -1), leg(long, 1)],
                                       f"SELL {short['tradingsymbol']} / BUY {long['tradingsymbol']}", context): return
    b.put(f"signal_{plan}", b.today())
    b.say(f"[{plan}] Nothing fits the capital and risk limits. No trade today.")

def bars_today(token):
    t = b.now()
    start = t.replace(hour=9, minute=15, second=0, microsecond=0, tzinfo=None)
    return [x for x in b.kite.historical_data(token, start, t.replace(tzinfo=None), "5minute")
            if x["date"].date() == t.date() and x["date"] + strategy.BAR <= t]

def scan_nifty(waiting):
    bars = bars_today(strategy.INDEX_TOKEN)
    journal.save_candles(b.db, bars)
    hit = strategy.first_breakout(bars)
    if not hit:
        opening = [x for x in bars if x["date"].time() < strategy.RANGE_END]
        if opening:
            b.log("scan", f"NIFTY {bars[-1]['close']}, range {min(x['low'] for x in opening)}-"
                          f"{max(x['high'] for x in opening)}: no breakout")
        return
    bar, side, high, low = hit
    if b.now() - (bar["date"] + strategy.BAR) > strategy.BAR:
        for plan in waiting: b.put(f"signal_{plan}", b.today())
        return b.say("NIFTY breakout happened before I was watching. No option trades today.")
    b.say(f"NIFTY signal: closed {bar['close']} outside {low}-{high} ({'up' if side == 'CE' else 'down'})")
    for plan in waiting:
        try:
            enter_nifty(plan, side, bar["close"], {"signal": "opening range breakout",
                        "direction": "up" if side == "CE" else "down", "nifty": bar["close"],
                        "range_high": high, "range_low": low})
        except Exception as ex:
            b.log("error", f"[{plan}] {type(ex).__name__}: {ex}")

def opening_levels():
    """Each stock's 09:15-09:30 high and low, downloaded once a day."""
    saved = json.loads(b.get("levels") or "{}")
    if saved.get("day") != b.today(): saved = {"day": b.today(), "levels": {}, "done": []}
    for name, token in tokens.items():
        if name in saved["levels"]: continue
        time.sleep(0.35)                              # Kite historical data rate limit
        opening = [x for x in bars_today(token) if x["date"].time() < strategy.RANGE_END]
        if len(opening) >= 3:
            saved["levels"][name] = [max(x["high"] for x in opening), min(x["low"] for x in opening)]
    b.put("levels", json.dumps(saved))
    return saved

def scan_stocks():
    if not tokens:
        tokens.update({i["tradingsymbol"]: i["instrument_token"] for i in b.kite.instruments("NSE")
                       if i["tradingsymbol"] in STOCKS})
        if len(tokens) < len(STOCKS): b.log("error", f"Not found on NSE: {sorted(set(STOCKS) - set(tokens))}")
    saved = opening_levels()
    levels, done = saved["levels"], set(saved["done"])
    quotes = b.kite.quote([f"NSE:{n}" for n in levels])          # one request for all of them
    above = [n for n, (high, _) in levels.items() if n not in done and quotes[f"NSE:{n}"]["last_price"] > high]
    fresh = []
    for name in above:
        time.sleep(0.35)
        bars = bars_today(tokens[name])
        high, low = levels[name]
        first = next((x for x in bars if x["date"].time() >= strategy.RANGE_END and x["close"] > high), None)
        if not first: continue
        done.add(name)                                # its first breakout has happened
        if first is bars[-1]: fresh.append(((first["close"] - high) / high, name, first["close"], high, low))
    saved["done"] = sorted(done)
    b.put("levels", json.dumps(saved))
    b.log("scan", f"Stocks checked: {len(levels)}, above opening high: {len(above)}, fresh breakouts: "
                  f"{', '.join(f[1] for f in fresh) or 'none'}")
    for _, name, close, high, low in sorted(fresh, reverse=True):
        key = f"NSE:{name}"
        ask = b.kite.quote([key])[key]["depth"]["sell"][0]["price"]
        qty = int((CAPITAL + min(total("E"), 0) - 30) // ask) if ask else 0
        if qty < 1:
            b.log("option", f"[E] {name} at {ask}: rejected, one share costs more than the plan has")
            continue
        if take("E", [{"key": key, "sign": 1, "qty": qty, "entry": 0}], f"BUY {name}",
                {"signal": "opening range breakout", "close": close, "range_high": high, "range_low": low}): return

def scan():
    """Once per completed 5-minute candle."""
    t = b.now()
    if t.weekday() > 4 or not strategy.RANGE_END < t.time() <= dtime(14, 50): return
    slot = f"{b.today()} {t.hour}:{t.minute // 5}"
    if b.get("scanned") == slot or t.second < 5: return
    b.put("scanned", slot)
    if not b.logged_in() or b.get("paused"):
        return b.log("scan", f"Not scanning: {'paused' if b.logged_in() else 'not logged in'}")
    waiting = [p for p in NAMES if b.get(f"signal_{p}") != b.today() and not b.get(f"halted_{p}")]
    options = [p for p in waiting if p != "E"]
    if options: scan_nifty(options)
    if "E" in waiting: scan_stocks()

def close(row, exit_prices, why):
    legs, plan = json.loads(row["legs"]), row["plan"]
    pnl = gross(legs, exit_prices) - charges(plan, legs)
    net = abs(sum(l["sign"] * p for l, p in zip(legs, exit_prices)))
    with b.db:
        b.db.execute("UPDATE trades SET exit=?, pnl=?, status='CLOSED' WHERE id=?", (round(net, 2), round(pnl), row["id"]))
    shadow = "" if row["approved"] else " (shadow, not counted)"
    b.say(f"[{plan}] CLOSED{shadow} {row['symbol']} ({why}). P&L {pnl:.0f}, plan total {total(plan):.0f}")
    if -total(plan) >= MAX_LOSS:
        b.put(f"halted_{plan}", 1)
        b.say(f"[{plan}] Loss limit hit. This plan is halted permanently.")

def monitor(force=None):
    if not b.logged_in(): return
    t = b.now()
    slot = f"{b.today()} {t.hour}:{t.minute // 5}"
    report = b.get("marked") != slot
    for row in open_trades():
        try:
            legs = json.loads(row["legs"])
            now_prices = prices(legs, closing=True)
            g = gross(legs, now_prices)
            b.put(f"mark_{row['id']}", round(g))
            if report: b.log("position", f"[{row['plan']}] {row['symbol']}: {g:.0f} (stop -{row['stop']:.0f}, target {row['target']:.0f})")
            why = (force or ("stop" if g <= -row["stop"] else "target" if g >= row["target"]
                   else "square off" if t.time() >= SQUARE_OFF or row["day"] != b.today() else None))
            if why: close(row, now_prices, why)
        except Exception as ex:                        # one bad quote must not block the others
            if report or force: b.log("error", f"[{row['plan']}] cannot price {row['symbol']}: {ex}")
    if report: b.put("marked", slot)

def summary():
    lines = []
    for plan, name in NAMES.items():
        rows = b.db.execute("SELECT pnl, approved FROM trades WHERE day=? AND plan=?", (b.today(), plan)).fetchall()
        real = sum(r["pnl"] or 0 for r in rows if r["approved"])
        shadow = sum(r["pnl"] or 0 for r in rows if not r["approved"])
        lines.append(f"{plan} {name}: today {real:.0f}, total {total(plan):.0f}"
                     + (f", judge-rejected would have made {shadow:.0f}" if any(not r["approved"] for r in rows) else ""))
    return "\n".join(lines)
