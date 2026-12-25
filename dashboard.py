"""Read-only dashboard. Runs as its own service; cannot place or change trades."""
import base64, json, os, secrets, time
from datetime import datetime, timedelta
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo
import journal

IST = ZoneInfo("Asia/Kolkata")

def table(head, rows):
    if not rows: return "<p class=m>Nothing recorded.</p>"
    cells = lambda tag, r: "".join(f"<{tag}>{escape('' if v is None else str(v))}</{tag}>" for v in r)
    return f"<div class=s><table><tr>{cells('th', head)}</tr>{''.join(f'<tr>{cells(chr(116)+chr(100), r)}</tr>' for r in rows)}</table></div>"

def chart(bars):
    if len(bars) < 2: return "<p class=m>No market data saved for this day.</p>"
    opening = [b for b in bars if b["ts"][11:16] < "09:30"]
    lines = [max(b["high"] for b in opening), min(b["low"] for b in opening)] if opening else []
    lo, hi = min(b["low"] for b in bars), max(b["high"] for b in bars)
    y = lambda v: 190 - (v - lo) / ((hi - lo) or 1) * 180
    pts = " ".join(f"{i * 700 / (len(bars) - 1):.1f},{y(b['close']):.1f}" for i, b in enumerate(bars))
    marks = "".join(f"<line x1=0 x2=700 y1={y(v):.1f} y2={y(v):.1f} stroke=orange stroke-dasharray=4 />" for v in lines)
    return (f"<svg viewBox='0 0 700 200'>{marks}<polyline points='{pts}' fill=none stroke=currentColor /></svg>"
            f"<p class=m>NIFTY 5-minute closes, low {lo}, high {hi}. Dashed: opening range.</p>")

def page(day):
    db = journal.connect()
    now = datetime.now(IST)
    today = now.date().isoformat()
    state = lambda k: (db.execute("SELECT v FROM state WHERE k=?", (k,)).fetchone() or [None])[0]
    plan_total = lambda p: db.execute("SELECT COALESCE(SUM(pnl),0) FROM trades WHERE plan=? AND approved=1", (p,)).fetchone()[0]
    try: age = (now - datetime.fromisoformat(state("alive"))).total_seconds()
    except (TypeError, ValueError): age = 1e9
    session = (now - timedelta(hours=6)).date().isoformat()
    pos = db.execute("SELECT * FROM trades WHERE status='OPEN' AND plan IS NOT NULL").fetchall()
    cards = [("Bot", "running" if age < 120 else "NOT RESPONDING"), ("Mode", "PAPER"),
             ("Kite login", "yes" if state("token_day") == session else "no"),
             ("Entries", "paused" if state("paused") else "on")]
    for p, name in (("F", "Option buying"), ("S", "Hedged spread"), ("E", "Stock intraday")):
        cards.append((f"{p}: {name}", f"{plan_total(p):.0f}" + (" HALTED" if state(f"halted_{p}") else "")))
    cards.append(("Open now", ", ".join(f"{r['plan']}{'' if r['approved'] else ' shadow'}: {state('mark_' + str(r['id']))}" for r in pos) or "none"))
    days = db.execute("""SELECT d.day, COUNT(t.id), COALESCE(SUM(CASE WHEN t.approved=0 THEN 0 ELSE t.pnl END),0) FROM
        (SELECT day FROM events UNION SELECT day FROM trades WHERE day!='rejected') d
        LEFT JOIN trades t ON t.day=d.day GROUP BY d.day ORDER BY d.day DESC""").fetchall()
    trades = db.execute("SELECT plan,CASE approved WHEN 0 THEN 'no (shadow)' ELSE 'yes' END,symbol,qty,entry,stop,target,exit,pnl,status,reason FROM trades WHERE day=?", (day,)).fetchall()
    events = db.execute("SELECT time,kind,message FROM events WHERE day=? ORDER BY id DESC", (day,)).fetchall()
    bars = db.execute("SELECT * FROM candles WHERE day=? ORDER BY ts", (day,)).fetchall()
    job = json.loads(state("backtest") or "null")
    db.close()
    backtest = ""
    if job:
        running = not job["text"].startswith(("Finished", "Stopped"))
        note = job["text"] + (" (no update for 5 minutes; it may have died)" if running and time.time() - job["at"] > 300 else "")
        bar = f"<progress max={int(job['total'])} value={int(job['done'])}></progress> " if job["total"] else ""
        backtest = f"<h3>Backtest job</h3><p>{bar}{escape(note)} <span class=m>({int(job['requests'])} requests)</span></p>"
    refresh = "<meta http-equiv=refresh content=30>" if day == today else ""
    links = "".join(f"<tr><td><a href='?day={escape(d[0])}'>{escape(d[0])}</a></td><td>{d[1]}</td><td>{d[2]:.0f}</td></tr>" for d in days)
    return f"""<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">{refresh}
<title>Trading bot</title><style>
:root{{color-scheme:light dark}}body{{font:14px system-ui;max-width:900px;margin:auto;padding:12px}}
.c{{display:inline-block;border:1px solid #8886;border-radius:8px;padding:8px 12px;margin:0 6px 6px 0}}
.c b{{display:block;font-size:16px}}.m{{opacity:.65}}.s{{overflow-x:auto}}svg{{width:100%}}
table{{border-collapse:collapse;width:100%}}td,th{{border-bottom:1px solid #8884;padding:5px 8px;text-align:left;vertical-align:top;white-space:pre-wrap}}
</style><h2>Trading bot</h2>{''.join(f"<div class=c>{escape(k)}<b>{escape(v)}</b></div>" for k, v in cards)}{backtest}
<h3>{escape(day)}</h3>{chart(bars)}
<h3>Trades and rejections</h3>{table(("Plan","Approved","Trade","Qty","Entry","Stop ₹","Target ₹","Exit","P&L","Status","Judge reason"), [tuple(r) for r in trades])
  if trades else "<p class=m>No trades. Rejections appear in the activity log.</p>"}
<h3>Activity (newest first)</h3>{table(("Time","Type","What happened"), [tuple(r) for r in events])}
<h3>History</h3><table><tr><th>Day</th><th>Trades</th><th>P&L</th></tr>{links}</table>"""

class Handler(BaseHTTPRequestHandler):
    timeout = 10
    def do_GET(self):
        want = "Basic " + base64.b64encode(f"admin:{os.environ['DASHBOARD_PASSWORD']}".encode()).decode()
        if not secrets.compare_digest(self.headers.get("Authorization", "").encode(), want.encode()):
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="trading"')
            self.end_headers()
            return
        url = urlparse(self.path)
        day = parse_qs(url.query).get("day", [datetime.now(IST).date().isoformat()])[0][:10]
        body = page(day).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)
    def log_message(self, *args):
        pass

if __name__ == "__main__":
    if len(os.environ.get("DASHBOARD_PASSWORD", "")) < 12:
        raise SystemExit("Set DASHBOARD_PASSWORD (12+ characters) in .env")
    ThreadingHTTPServer(("127.0.0.1", 8081), Handler).serve_forever()
