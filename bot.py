"""Trading bot: PAPER TRADING ONLY. There is no code here that places a real order."""
import json, os, re, secrets, shlex, subprocess, sys, time, traceback
from datetime import datetime, time as dtime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, quote as urlquote, urlparse
from zoneinfo import ZoneInfo
import requests
from kiteconnect import KiteConnect
from kiteconnect.exceptions import TokenException
import journal, plans, premarket, strategy

IST = ZoneInfo("Asia/Kolkata")
E = os.environ
TG = f"https://api.telegram.org/bot{E['TELEGRAM_TOKEN']}"
CHAT = int(E["TELEGRAM_CHAT_ID"])
kite = KiteConnect(api_key=E["KITE_API_KEY"])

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

# Kite tokens expire around 6 AM, so a "session day" starts then
def session_day(): return (now() - timedelta(hours=6)).date().isoformat()
def logged_in(): return get("token_day") == session_day()

def judge(proposal):
    """LLM veto. Any error, timeout or odd output means reject."""
    saved = json.loads(get("premarket") or "{}")
    if saved.get("day") == today(): proposal = dict(proposal, premarket=saved["text"])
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

plans.init(sys.modules[__name__])

def send_premarket():
    text = premarket.note()
    put("premarket", json.dumps({"day": today(), "text": text}))
    say(text)

def daily_messages():
    t = now()
    if t.weekday() > 4: return
    if dtime(8, 30) <= t.time() < plans.LAST_ENTRY and get("premarket_sent") != today():
        put("premarket_sent", today())
        send_premarket()
    if t.time() >= dtime(8, 45) and t.time() < plans.LAST_ENTRY and not logged_in() and get("reminded") != today():
        put("reminded", today())
        say("Good morning. Please log in using your bookmark.")
    if t.time() >= dtime(15, 20) and get("summary") != today():
        put("summary", today())
        if logged_in():                       # keep the full day of candles
            start = t.replace(hour=9, minute=15, second=0, microsecond=0, tzinfo=None)
            try: journal.save_candles(db, kite.historical_data(strategy.INDEX_TOKEN, start, t.replace(tzinfo=None), "5minute"))
            except Exception as ex: log("error", f"Could not save candles: {type(ex).__name__}")
        say("Day end\n" + plans.summary())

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
        halted = [p for p in plans.NAMES if get(f"halted_{p}")]
        say(f"PAPER | logged in: {logged_in()} | paused: {bool(get('paused'))} | halted plans: {halted or 'none'}")
    elif cmd == "/position":
        rows = plans.open_trades()
        say("\n".join(f"[{r['plan']}] {r['symbol']}: {get('mark_' + str(r['id']))}{'' if r['approved'] else ' (shadow)'}" for r in rows) or "No open positions")
    elif cmd == "/pnl": say(plans.summary())
    elif cmd == "/trades":
        rows = db.execute("SELECT * FROM trades WHERE plan IS NOT NULL ORDER BY id DESC LIMIT 10").fetchall()
        say("\n".join(f"{r['day']} [{r['plan']}] {r['symbol']} {r['status']} pnl={r['pnl']} approved={r['approved']}" for r in rows) or "No trades")
    elif cmd == "/backtest":
        if not logged_in(): return say("Log in first")
        capital = int(arg) if arg.strip().isdigit() else plans.CAPITAL
        subprocess.Popen([sys.executable, "backtest.py", "--notify", f"--capital={capital}"])
        say("Backtest started. The result will follow.")
    elif cmd == "/premarket": send_premarket()
    elif cmd == "/pause": put("paused", 1); say("Paused: no new entries")
    elif cmd == "/resume":
        with db: db.execute("DELETE FROM state WHERE k='paused'")
        say("Resumed")
    elif cmd == "/kill":
        put("paused", 1)
        plans.monitor(force="kill")
        left = len(plans.open_trades())
        say(f"Killed: paused. {left} position(s) could not be priced and remain open." if left else "Killed: paused, all paper positions closed")
    else: say("/login /status /position /pnl /trades /backtest /premarket /pause /resume /kill")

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
            plans.monitor()
            plans.scan()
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
