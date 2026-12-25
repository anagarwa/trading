"""Fetch one expired NIFTY option from ICICIdirect Breeze to confirm historical data works."""
import getpass, os, urllib.parse
from breeze_connect import BreezeConnect

env = dict(os.environ)
if os.path.exists(".env"):
    for line in open(".env"):
        k, sep, v = line.strip().partition("=")
        if sep: env.setdefault(k, v.strip('"'))
key = env.get("BREEZE_API_KEY") or getpass.getpass("Breeze API key (hidden): ")
secret = env.get("BREEZE_API_SECRET") or getpass.getpass("Breeze secret (hidden): ")

print("Open this, log in, and copy the apisession value:")
print("https://api.icicidirect.com/apiuser/login?api_key=" + urllib.parse.quote_plus(key))
session = input("apisession: ").strip()

breeze = BreezeConnect(api_key=key)
breeze.generate_session(api_secret=secret, session_token=session)
res = breeze.get_historical_data_v2(
    interval="5minute", from_date="2025-02-03T09:15:00.000Z", to_date="2025-02-03T15:30:00.000Z",
    stock_code="NIFTY", exchange_code="NFO", product_type="options",
    expiry_date="2025-02-06T07:00:00.000Z", right="call", strike_price="23200")
rows = res.get("Success") or []
print(f"Status {res.get('Status')}, error {res.get('Error')}, candles {len(rows)} (a full day is about 75)")
for r in rows[:3] + rows[-2:]:
    print(r["datetime"], r["open"], r["high"], r["low"], r["close"], r.get("volume"))
