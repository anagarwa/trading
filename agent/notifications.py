import logging
import requests
import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart

from config import (
    TELEGRAM_BOT_TOKEN, 
    TELEGRAM_CHAT_ID, 
    EMAIL_SENDER, 
    EMAIL_PASSWORD, 
    EMAIL_RECEIVER
)

logger = logging.getLogger(__name__)

SMTP_SERVER = "smtp.gmail.com"
SMTP_PORT = 587

def _send(message: str, subject: str = "📈 Algo Trading Notification"):
    """Sends notifications to both Telegram and Gmail simultaneously."""
    
    # ------------------ 1. TELEGRAM NOTIFICATION ------------------
    if TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID:
        try:
            # Combining Subject and Body for Telegram layout
            tg_text = f"*{subject}*\n\n{message}"
            url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
            payload = {
                "chat_id": TELEGRAM_CHAT_ID,
                "text": tg_text,
                "parse_mode": "Markdown"
            }
            # Set a short timeout so a blocked network doesn't hang your main trading script
            response = requests.post(url, json=payload, timeout=5)
            if response.status_code == 200:
                logger.debug("Telegram notification sent successfully.")
            else:
                logger.warning(f"Telegram API responded with code {response.status_code}")
        except Exception as e:
            # Quietly log the exception so the script flows right into the email step
            logger.warning(f"Telegram dispatch paused or blocked right now: {e}")
    else:
        logger.debug("Telegram notifications skipped: Credentials missing.")

    # ------------------ 2. GMAIL NOTIFICATION ---------------------
    if EMAIL_SENDER and EMAIL_PASSWORD and EMAIL_RECEIVER:
        try:
            msg = MIMEMultipart()
            msg['From'] = EMAIL_SENDER
            msg['To'] = EMAIL_RECEIVER
            msg['Subject'] = subject

            msg.attach(MIMEText(message, 'plain'))

            server = smtplib.SMTP(SMTP_SERVER, SMTP_PORT)
            server.starttls()
            server.login(EMAIL_SENDER, EMAIL_PASSWORD)
            
            server.sendmail(EMAIL_SENDER, EMAIL_RECEIVER, msg.as_string())
            server.quit()
            logger.debug("Email notification sent successfully.")
        except Exception as e:
            logger.warning(f"Email notification failed to deliver: {e}")
    else:
        logger.debug("Email notifications skipped: Credentials missing.")


def notify_buy(pool_name: str, symbol: str, quantity: int, price: float,
               amount_invested: float, capital_remaining: float):
    subject = f"✅ BUY: {symbol} [{pool_name.upper()}]"
    body = (
        f"BUY Order Executed [{pool_name.upper()}]\n"
        f"Stock: {symbol}\n"
        f"Qty: {quantity} @ ₹{price:,.2f}\n"
        f"Invested: ₹{amount_invested:,.2f}\n"
        f"Pool Capital Remaining: ₹{capital_remaining:,.2f}"
    )
    _send(body, subject=subject)


def notify_sell(pool_name: str, symbol: str, reason: str, pnl: float,
                capital_remaining: float, profit_booked_total: float):
    pnl_str = f"+₹{pnl:,.2f}" if pnl >= 0 else f"-₹{abs(pnl):,.2f}"
    emoji = "💚" if pnl >= 0 else "🔴"
    subject = f"{emoji} SELL: {symbol} [{pool_name.upper()}]"
    body = (
        f"SELL Order Executed [{pool_name.upper()}]\n"
        f"Stock: {symbol}\n"
        f"Reason: {reason}\n"
        f"P&L: {pnl_str}\n"
        f"Pool Capital Remaining: ₹{capital_remaining:,.2f}\n"
        f"Total Profit Booked: ₹{profit_booked_total:,.2f}"
    )
    _send(body, subject=subject)


def notify_hold(pool_name: str, symbol: str, pnl_pct: float, capital_remaining: float):
    emoji = "🟢" if pnl_pct >= 0 else "🟡"
    subject = f"{emoji} HOLD: {symbol} [{pool_name.upper()}]"
    body = (
        f"HOLD Condition Met [{pool_name.upper()}]\n"
        f"Stock: {symbol}\n"
        f"P&L Change: {pnl_pct:+.2f}%\n"
        f"Pool Capital Remaining: ₹{capital_remaining:,.2f}"
    )
    _send(body, subject=subject)


def notify_run_summary(nifty50, smallcap50, sell_only: bool):
    mode = "SELL-ONLY" if sell_only else "FULL"
    subject = f"📊 Algo Run Complete ({mode})"

    def _pool_line(pool) -> str:
        if pool.holdings:
            h = pool.holdings[0]
            return (
                f"  📦 Stock: {h['symbol']} × {h['quantity']} @ ₹{h['buy_price']:,.2f}\n"
                f"  💰 Remaining Capital: ₹{pool.capital_remaining:,.2f} | Booked Profit: ₹{pool.profit_booked:,.2f}"
            )
        return (
            f"  💵 Available Cash: ₹{pool.capital_remaining:,.2f} | Booked Profit: ₹{pool.profit_booked:,.2f}"
        )

    body = (
        f"Trading execution cycle completed under {mode} processing mode.\n\n"
        f"--- NIFTY 50 POOL ---\n{_pool_line(nifty50)}\n\n"
        f"--- SMALLCAP 50 POOL ---\n{_pool_line(smallcap50)}"
    )
    _send(body, subject=subject)


def notify_skip(reason: str):
    _send(f"Execution Cycle Skipped.\nReason: {reason}", subject="⏭ SKIP: Process Run")


def notify_error(error_msg: str):
    _send(f"Critical runtime error caught inside loop script:\n\n{error_msg}", subject="🚨 ERROR: Bot Exception Caught")
