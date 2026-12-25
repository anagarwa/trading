"""Hedged credit-spread backtest on real Breeze candles. RULES FIXED BEFORE ANY RESULTS.

Entry 09:45. Every sold option is hedged by a bought one 200 points further out. One lot (65).
Nearest weekly expiry after today (except E). Exit when the loss equals the credit (stop),
half the credit is earned (target), or at 15:10. Checked on 5-minute closes.
  A condor, short strikes 200 points out       B condor, short strikes 100 points out
  C sell the side away from the 20-day trend (100 out)
  D after an opening-range breakout, sell the opposite side (100 out, enters after the breakout)
  E condor 100 out, on expiry day only
PASS: profit after costs in all three periods, 30+ trades in each, worst fall <= 20% of capital.
Usage: venv-breeze/bin/python spreads.py [months=36] [capital=100000] [--background]
"""
import os, subprocess, sys
from datetime import date, datetime, timedelta, time as dtime
import backtest_real as br
import journal, strategy
from backtest import stats

LOT, WIDTH, SLIP, LEG_CHARGES, MIN_CREDIT, ENTRY = 65, 200, .01, 50, 10, dtime(9, 45)

def trade(day, expiry, spot, when, sides, out, slip=SLIP):
    """sides: ('CE','PE'). Returns a dict, 'missing', or None."""
    atm = round(spot / 50) * 50
    legs = []                                            # (sign: +1 sold, -1 bought, candles by time)
    for side in sides:
        direction = 1 if side == "CE" else -1
        for sign, distance in ((1, out), (-1, out + WIDTH)):
            bars = {c["date"]: c for c in br.option_day(day, expiry, atm + direction * distance, side)}
            if when not in bars: return "missing"
            legs.append((sign, bars))
    credit = sum(sign * bars[when]["open"] for sign, bars in legs)
    if credit < MIN_CREDIT: return None
    times = [t for t in sorted(set.intersection(*[set(b) for _, b in legs])) if t >= when]
    why = "time"
    for t in times:
        value = sum(sign * bars[t]["close"] for sign, bars in legs)      # cost to close
        if value >= 2 * credit: why = "stop"; break
        if value <= 0.5 * credit: why = "target"; break
        if (t + strategy.BAR).time() >= dtime(15, 10): break
    premiums = sum(bars[when]["open"] + bars[t]["close"] for _, bars in legs)
    gross = (credit - value) * LOT
    return {"gross": gross, "pnl": gross - premiums * slip * LOT - LEG_CHARGES * len(legs), "why": why}

def one_day(name, day, bars, closes, trading_days, slip=SLIP):
    expiry = br.expiry_after(day, trading_days)
    at = next((b for b in bars if b["date"].time() == ENTRY), None)
    out, sides = 200 if name == "A" else 100, ("CE", "PE")
    if name == "C":
        sides = ("PE",) if closes[-1] > sum(closes[-20:]) / 20 else ("CE",)
    if name == "D":
        hit = strategy.first_breakout(bars)
        if not hit: return None
        sides = ("PE",) if hit[1] == "CE" else ("CE",)
        at = next((b for b in bars if b["date"] >= hit[0]["date"] + strategy.BAR), None)
    if name == "E":
        if br.expiry_after(day - timedelta(days=1), trading_days) != day: return None
        expiry = day
    if not at or not expiry: return None
    return trade(day, expiry, at["open"], at["date"], sides, out, slip)

NAMES = {"A": "condor 200 out", "B": "condor 100 out", "C": "trend side", "D": "after breakout", "E": "expiry day"}

def report(days, start, months, capital):
    ordered = sorted(days)
    wanted = [d for d in ordered if start <= d < date.today()]
    results, low, missing = {n: [] for n in NAMES}, {n: [] for n in NAMES}, 0
    closes, seen = [], 0
    for day in ordered:
        if day in wanted and len(closes) >= 20:
            if seen % 5 == 0: br.progress(f"Spreads: testing {day}", seen, len(wanted))
            seen += 1
            for n in NAMES:
                t = one_day(n, day, days[day], closes, set(days))
                if t == "missing": missing += 1
                elif t:
                    results[n].append((day, t))
                    low[n].append(one_day(n, day, days[day], closes, set(days), slip=.0025)["pnl"])   # cached
        closes.append(days[day][-1]["close"])
    cuts = [wanted[len(wanted) // 3], wanted[2 * len(wanted) // 3]]
    mean = lambda xs: sum(xs) / len(xs) if xs else 0
    lines = [f"HEDGED SPREADS, real prices, {months} months, capital {capital}, one lot",
             f"Trades skipped for missing data: {missing}",
             "name: all trades / avg before costs / after / after at 0.25% slippage",
             "then trades/avg/worst fall for oldest | middle | newest third"]
    passed = []
    for n, label in NAMES.items():
        r = results[n]
        lines += ["", f"{n} {label}: {len(r)} / {mean([t['gross'] for _, t in r]):.0f} / "
                      f"{mean([t['pnl'] for _, t in r]):.0f} / {mean(low[n]):.0f}"]
        parts = [stats([x for x in r if x[0] < cuts[0]]), stats([x for x in r if cuts[0] <= x[0] < cuts[1]]),
                 stats([x for x in r if x[0] >= cuts[1]])]
        lines.append("  " + " | ".join(f"{c}/{a:.0f}/{d:.0f}" for c, a, d in parts))
        if months >= 24 and all(c >= 30 and a > 0 for c, a, _ in parts) and stats(r)[2] <= 0.2 * capital:
            passed.append(n)
    lines += ["", f"Passed: {', '.join(passed) or 'NONE. Do not go live.'}" if months >= 24
              else "PREVIEW ONLY: too few trades to pass or fail anything."]
    return "\n".join(lines)

def main():
    args = [a for a in sys.argv[1:] if a != "--background"]
    months = int(args[0]) if args else 36
    capital = int(args[1]) if len(args) > 1 else 100_000
    if "--background" in sys.argv:
        key, secret, session = br.settings()
        env = dict(os.environ, BREEZE_API_KEY=key, BREEZE_API_SECRET=secret, BREEZE_SESSION=session)
        with open("backtest.log", "w") as out:
            subprocess.Popen([sys.executable, os.path.abspath(__file__), *args], env=env, stdout=out,
                             stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
        print("Running in the background. Watch the dashboard, or: tail -f backtest.log")
        return
    try:
        br.progress("Starting spreads test")
        br.breeze = br.login()
        end = date.today() - timedelta(days=1)
        start = end - timedelta(days=round(months * 30.4))
        days = br.index_days(start - timedelta(days=45), end)
        text = report(days, start, months, capital)
        print("\n" + text + f"\n({br.calls} requests used)")
        journal.log(journal.connect(), "backtest", text)
        br.progress("Finished spreads test. Result is in the Activity log.", 1, 1)
    except BaseException as ex:
        br.progress(f"Stopped: {type(ex).__name__}. See backtest.log; run again to resume.")
        raise

if __name__ == "__main__":
    main()
