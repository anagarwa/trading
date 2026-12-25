"""F&O starter: PAPER TRADING ONLY. There is no code here that places a real order."""
import json, os, re, secrets, shlex, subprocess, sys, time, traceback
from datetime import datetime, time as dtime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, quote as urlquote, urlparse
from zoneinfo import ZoneInfo
import requests
from kiteconnect import KiteConnect
from kiteconnect.exceptions import TokenException
import journal, strategy

IST = ZoneInfo("Asia/Kolkata")
E = os.environ
TG = f"https://api.telegram.org/bot{E['TELEGRAM_TOKEN']}"
CHAT = int(E["TELEGRAM_CHAT_ID"])
kite = KiteConnect(api_key=E["KITE_API_KEY"])

CAPITAL, MAX_TOTAL_LOSS, MAX_TRADES_DAY = 10_000, 3_000, 1
STOP_PCT, TARGET_PCT, CHARGES = 0.20, 0.30, 60      # CHARGES: rough round trip, INR
MIN_PREMIUM = 40                                    # skip far out-of-the-money options
OPEN, LAST_ENTRY, SQUARE_OFF = dtime(9, 20), dtime(14, 45), dtime(15, 10)

db = journal.connect()
db.executescript("""
CREATE TABLE IF NOT EXISTS trades(id INTEGER PRIMARY KEY, day TEXT, symbol TEXT, qty INT,
  entry REAL, stop REAL, target REAL, exit REAL, pnl REAL, status TEXT, reason TEXT);
CREATE TABLE IF NOT EXISTS state(k TEXT PRIMARY KEY, v TEXT);""")

def get(k, default=None):
    r = db.execute("SELECT v FROM state WHERE k=?", (k,)).fetchone()
    return r["v"] if r else default

def put(k, v):
    with db:
        db.execute("INSERT OR REPLACE INTO state VALUES(?,?)", (k, str(v)))

def now(): return datetime.now(IST)
def today(): return now().date().isoformat()

def log(kind, message): journal.log(db, kind, message)

def say(text, record=True):
    if record: log("message", text)
    try:
        requests.post(f"{TG}/sendMessage", json={"chat_id": CHAT, "text": text[:4000]}, timeout=10)
    except requests.RequestException:
        log("error", "Telegram send failed")

def position(): return db.execute("SELECT * FROM trades WHERE status='OPEN'").fetchone()
def total_pnl(): return db.execute("SELECT COALESCE(SUM(pnl),0) s FROM trades").fetchone()["s"]
# Kite tokens expire around 6 AM, so a "session day" starts then
def session_day(): return (now() - timedelta(hours=6)).date().isoformat()
def logged_in(): return get("token_day") == session_day()

def quote(symbol):
    key = f"NFO:{symbol}"
    q = kite.quote([key])[key]
    ts = q.get("timestamp")                          # exchange time, naive IST
    if not ts or (now().replace(tzinfo=None) - ts).total_seconds() > 60:
        raise RuntimeError("stale price (market closed or feed problem)")
    return q["last_price"]

def risk_check(price, qty):
    """Return a rejection reason, or None. Has the final say on entries."""
    t = now()
    if get("halted"): return "halted permanently"
    if get("paused"): return "paused"
    if t.weekday() > 4 or not OPEN <= t.time() <= LAST_ENTRY: return "outside entry hours"
    if position(): return "position already open"
    n = db.execute("SELECT COUNT(*) c FROM trades WHERE day=?", (today(),)).fetchone()["c"]
    if n >= MAX_TRADES_DAY: return "daily trade limit reached"
    if price * qty + CHARGES > CAPITAL + min(total_pnl(), 0): return f"one lot costs {price*qty:.0f}, over capital"
    if -total_pnl() + price * qty * STOP_PCT + CHARGES > MAX_TOTAL_LOSS: return "would risk breaching total loss limit"
    return None

def judge(proposal):
    """LLM veto. Any error, timeout or odd output means reject."""
    prompt = ("You are a cautious trade reviewer. You may only approve or reject. "
              "Reply with JSON only: {\"decision\":\"approve\"|\"reject\",\"reason\":\"...\"}\n"
              + json.dumps(proposal))
    cmd = shlex.split(E.get("JUDGE_CMD", "sudo -n -H -u judge /home/judge/.local/bin/claude"))
    cmd += ["-p", "--output-format", "json", "--tools", "", "--strict-mcp-config"]
    try:
        out = subprocess.run(cmd, input=prompt, capture_output=True, text=True,
                             timeout=60, cwd="/tmp", check=True).stdout
        text = json.loads(out)["result"]
        ans = json.loads(re.search(r"\{.*\}", text, re.S).group())
        log("judge", f"input {json.dumps(proposal)} | answer {json.dumps(ans)}")
        return ans["decision"] == "approve", str(ans.get("reason", ""))[:300]
    except Exception as ex:
        log("error", f"Judge failed: {type(ex).__name__}: {ex}")
        return False, f"judge unavailable: {type(ex).__name__}"

def place(row, context):
    """Risk check, judge, then paper fill."""
    symbol, qty = row["tradingsymbol"], row["lot_size"]
    price = quote(symbol)
    why = risk_check(price, qty)
    if why: return say(f"Risk engine rejected {symbol}: {why}")
    ok, reason = judge({"symbol": symbol, "price": price, "qty": qty, "expiry": str(row["expiry"]),
                        "time": now().isoformat(), "stop_pct": STOP_PCT, "target_pct": TARGET_PCT, **context})
    say(f"Judge {'APPROVED' if ok else 'REJECTED'} {symbol}: {reason}")
    fill = quote(symbol) if ok else None
    if ok and (abs(fill / price - 1) > 0.02 or risk_check(fill, qty)):
        return say("Price or limits changed while judging. No trade.")
    with db:
        db.execute("INSERT INTO trades(day,symbol,qty,entry,stop,target,status,reason) VALUES(?,?,?,?,?,?,?,?)",
                   (today() if ok else "rejected", symbol, qty, fill or price,
                    (fill or price) * (1 - STOP_PCT), (fill or price) * (1 + TARGET_PCT),
                    "OPEN" if ok else "REJECTED", reason))
    if ok: say(f"PAPER BUY {qty} {symbol} @ {fill}")

def enter(symbol):
    """Manual plumbing test."""
    if not logged_in(): return say("Not logged in. Send /login")
    row = next((i for i in kite.instruments("NFO") if i["tradingsymbol"] == symbol), None)
    if not row or row["name"] != "NIFTY" or row["instrument_type"] not in ("CE", "PE"):
        return say("Use a NIFTY option symbol exactly as shown in Kite")
    place(row, {"source": "manual plumbing test"})

def pick_option(side, spot):
    """Nearest-to-money NIFTY option (next expiry after today) that fits capital and loss limits."""
    rows = [i for i in kite.instruments("NFO") if i["name"] == "NIFTY"
            and i["instrument_type"] == side and i["expiry"] > now().date()]
    if not rows: return None
    expiry = min(i["expiry"] for i in rows)
    otm = 1 if side == "CE" else -1
    rows = sorted((i for i in rows if i["expiry"] == expiry and (i["strike"] - spot) * otm >= -50),
                  key=lambda i: abs(i["strike"] - spot))[:15]
    quotes = kite.quote([f"NFO:{i['tradingsymbol']}" for i in rows])
    for i in rows:
        price = quotes.get(f"NFO:{i['tradingsymbol']}", {}).get("last_price", 0)
        why = f"premium below {MIN_PREMIUM}" if price < MIN_PREMIUM else risk_check(price, i["lot_size"])
        log("option", f"{i['tradingsymbol']} at {price}: {'rejected, ' + why if why else 'selected'}")
        if not why: return i
    return None

def scan():
    """Run the strategy once per completed 5-minute candle; one signal per day."""
    t = now()
    if t.weekday() > 4 or not strategy.RANGE_END < t.time() <= dtime(14, 50): return
    slot = f"{today()} {t.hour}:{t.minute // 5}"
    if get("scanned") == slot or t.second < 5: return
    skip = ("not logged in" if not logged_in() else "halted" if get("halted") else "paused" if get("paused")
            else "position open" if position() else "today's signal already used" if get("signal_day") == today() else None)
    if skip:
        put("scanned", slot)
        return log("scan", f"Not scanning: {skip}")
    put("scanned", slot)
    start = t.replace(hour=9, minute=15, second=0, microsecond=0, tzinfo=None)
    bars = [b for b in kite.historical_data(strategy.INDEX_TOKEN, start, t.replace(tzinfo=None), "5minute")
            if b["date"].date() == t.date() and b["date"] + strategy.BAR <= t]
    journal.save_candles(db, bars)
    hit = strategy.first_breakout(bars)
    if not hit:
        opening = [b for b in bars if b["date"].time() < strategy.RANGE_END]
        if opening:
            log("scan", f"NIFTY {bars[-1]['close']}, range {min(b['low'] for b in opening)}-{max(b['high'] for b in opening)}: no breakout")
        return
    bar, side, high, low = hit
    put("signal_day", today())
    if t - (bar["date"] + strategy.BAR) > strategy.BAR:
        return say("Breakout happened before I was watching. No trade today.")
    say(f"Signal: {side}. NIFTY closed {bar['close']} outside {low}-{high}")
    row = pick_option(side, bar["close"])
    if not row: return say("No option fits the capital and risk limits. No trade today.")
    place(row, {"source": "opening range breakout", "direction": side, "nifty_close": bar["close"],
                "range_high": high, "range_low": low})

def daily_messages():
    t = now()
    if t.weekday() > 4: return
    if t.time() >= dtime(8, 45) and t.time() < LAST_ENTRY and not logged_in() and get("reminded") != today():
        put("reminded", today())
        say("Good morning. Please log in using your bookmark.")
    if t.time() >= dtime(15, 20) and get("summary") != today():
        put("summary", today())
        if logged_in():                       # keep the full day of candles
            start = t.replace(hour=9, minute=15, second=0, microsecond=0, tzinfo=None)
            try: journal.save_candles(db, kite.historical_data(strategy.INDEX_TOKEN, start, t.replace(tzinfo=None), "5minute"))
            except Exception as ex: log("error", f"Could not save candles: {type(ex).__name__}")
        rows = db.execute("SELECT * FROM trades WHERE day=?", (today(),)).fetchall()
        day = sum(r["pnl"] or 0 for r in rows)
        say(f"Day end: {len(rows)} paper trade(s), P&L {day:.0f}, total {total_pnl():.0f}")

def close(p, price, why):
    pnl = (price - p["entry"]) * p["qty"] - CHARGES
    with db:
        db.execute("UPDATE trades SET exit=?, pnl=?, status='CLOSED' WHERE id=?", (price, pnl, p["id"]))
    say(f"PAPER SELL {p['symbol']} @ {price} ({why}). P&L {pnl:.0f}, total {total_pnl():.0f}")
    if -total_pnl() >= MAX_TOTAL_LOSS:
        put("halted", 1)
        say("Total loss limit hit. Trading halted permanently.")

def monitor():
    p = position()
    if not p or not logged_in(): return
    price = quote(p["symbol"])
    put("mark", price)
    slot = f"{today()} {now().hour}:{now().minute // 5}"
    if get("marked") != slot:
        put("marked", slot)
        log("position", f"{p['symbol']} at {price} (stop {p['stop']:.2f}, target {p['target']:.2f})")
    if price <= p["stop"]: close(p, price, "stop")
    elif price >= p["target"]: close(p, price, "target")
    elif now().time() >= SQUARE_OFF or p["day"] != today(): close(p, price, "square off")

def finish_login(request_token):
    s = kite.generate_session(request_token, api_secret=E["KITE_API_SECRET"])
    kite.set_access_token(s["access_token"])
    put("token", s["access_token"]); put("token_day", session_day())
    say("Ready (paper mode)")

def login_link():
    if not E.get("CALLBACK_PORT"):
        return f"Log in, then send /login <request_token from the address bar>\n{kite.login_url()}"
    key = get("login_key")                     # fixed, so the link can be bookmarked
    if not key:
        key = secrets.token_urlsafe(24)
        put("login_key", key)
    return f"Bookmark this and keep it private:\n{kite.login_url()}&redirect_params={urlquote('state=' + key)}"

class Callback(BaseHTTPRequestHandler):
    timeout = 5
    def do_GET(self):
        url = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        code, msg = 400, "Login link not valid. Send /login again."
        key = get("login_key")
        if url.path == "/kite/callback" and key and secrets.compare_digest(q.get("state", "").encode(), key.encode()) and q.get("request_token"):
            try:
                finish_login(q["request_token"])
                code, msg = 200, "Logged in. You can close this page."
            except Exception as ex:
                say(f"Login failed: {type(ex).__name__}")
                msg = "Login failed. Send /login again."
        self.send_response(code)
        self.send_header("Content-Type", "text/plain")
        self.end_headers()
        self.wfile.write(msg.encode())
    def log_message(self, *args):              # keep tokens out of the journal
        pass

def start_callback():
    if not E.get("CALLBACK_PORT"): return None
    server = HTTPServer(("127.0.0.1", int(E["CALLBACK_PORT"])), Callback)
    server.timeout = 0                         # polled from the main loop
    return server

def command(text):
    cmd, _, arg = text.strip().partition(" ")
    log("command", cmd[:30])
    if cmd == "/login":
        if not arg: return say(login_link(), record=False)     # holds the login secret
        finish_login(arg.strip())
    elif cmd == "/status":
        say(f"PAPER | logged in: {logged_in()} | paused: {bool(get('paused'))} | halted: {bool(get('halted'))}")
    elif cmd == "/position":
        p = position()
        say(f"{p['symbol']} qty {p['qty']} entry {p['entry']} stop {p['stop']:.2f} now {quote(p['symbol'])}" if p else "No open position")
    elif cmd == "/pnl":
        say(f"Total {total_pnl():.0f}; room before halt {MAX_TOTAL_LOSS + total_pnl():.0f}")
    elif cmd == "/trades":
        rows = db.execute("SELECT * FROM trades ORDER BY id DESC LIMIT 10").fetchall()
        say("\n".join(f"{r['day']} {r['symbol']} {r['status']} pnl={r['pnl']} {r['reason']}" for r in rows) or "No trades")
    elif cmd == "/test": enter(arg.strip().upper())
    elif cmd == "/backtest":
        if not logged_in(): return say("Log in first")
        capital = int(arg) if arg.strip().isdigit() else CAPITAL
        subprocess.Popen([sys.executable, "backtest.py", "--notify", f"--capital={capital}"])
        say("Backtest started. The result will follow.")
    elif cmd == "/pause": put("paused", 1); say("Paused: no new entries")
    elif cmd == "/resume":
        with db: db.execute("DELETE FROM state WHERE k='paused'")
        say("Resumed")
    elif cmd == "/kill":
        put("paused", 1)
        p = position()
        if p: close(p, quote(p["symbol"]), "kill")
        say("Killed: paused, paper position closed")
    else: say("/login /status /position /pnl /trades /test SYMBOL /backtest /pause /resume /kill")

def poll_telegram(offset):
    """A Telegram outage must never stop position monitoring or scanning."""
    try:
        r = requests.get(f"{TG}/getUpdates", params={"offset": offset, "timeout": 5}, timeout=15).json()
    except (requests.RequestException, ValueError) as ex:
        if time.time() - float(get("tg_down", 0)) > 300:
            put("tg_down", time.time())
            log("error", f"Telegram unreachable ({type(ex).__name__}); trading loop continues")
        time.sleep(2)
        return offset
    for u in r.get("result", []):
        offset = u["update_id"] + 1
        put("offset", offset)
        m = u.get("message", {})
        if m.get("chat", {}).get("id") == CHAT and m.get("text"):
            command(m["text"])
    return offset

def main():
    if logged_in(): kite.set_access_token(get("token"))
    say("Bot started (paper mode)")
    offset, last_error, logged, logged_at = int(get("offset", 0)), 0, "", 0
    callback = start_callback()
    while True:
        try:
            offset = poll_telegram(offset)
            if callback: callback.handle_request()
            daily_messages()
            monitor()
            scan()
            put("alive", now().isoformat())
            if E.get("HEARTBEAT_URL"): requests.get(E["HEARTBEAT_URL"], timeout=5)
        except TokenException:
            put("token_day", "")
            say("Kite session expired. Please log in again.")
        except Exception as ex:
            traceback.print_exc()
            detail = f"{type(ex).__name__}: {ex}"
            if detail != logged or time.time() - logged_at > 300:
                log("error", detail)
                logged, logged_at = detail, time.time()
            if time.time() - last_error > 300:       # do not flood the phone
                say(f"Error: {type(ex).__name__}: {ex}" if not isinstance(ex, requests.RequestException) else "Network error")
                last_error = time.time()
            time.sleep(5)

if __name__ == "__main__":
    main()
