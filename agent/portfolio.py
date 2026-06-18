import json
import logging
import os
from datetime import datetime
import pytz

from config import NIFTY50_BUDGET, SMALLCAP50_BUDGET, DRY_RUN
from constants import NIFTY50_SYMBOLS, NIFTY_SMALLCAP_50_SYMBOLS
from agent.google_sheets import GoogleSheetsClient

logger = logging.getLogger(__name__)
IST = pytz.timezone("Asia/Kolkata")


class PoolPortfolio:
    """Manages a single capital pool using live broker-calculated data or mock targets."""

    def __init__(
        self,
        pool_name: str,
        capital_remaining: float,
        profit_booked: float,
        total_losses_taken: float,
        holdings: list[dict],
    ):
        self.pool_name = pool_name
        self.capital_remaining = capital_remaining
        self.profit_booked = profit_booked
        self.total_losses_taken = total_losses_taken
        self.holdings = holdings

    def has_holdings(self) -> bool:
        return len(self.holdings) > 0

    def record_buy(self, symbol: str, quantity: int, buy_price: float):
        amount_invested = round(quantity * buy_price, 2)

        if amount_invested > self.capital_remaining:
            raise RuntimeError(
                f"[{self.pool_name}] Capital guard: need ₹{amount_invested:,.2f} but only "
                f"₹{self.capital_remaining:,.2f} available."
            )

        self.capital_remaining = round(self.capital_remaining - amount_invested, 2)
        
        # Check if the stock is already in holdings to prevent duplicates
        existing = self._find_holding(symbol)
        if existing:
            total_qty = existing["quantity"] + quantity
            total_cost = existing["amount_invested"] + amount_invested
            existing["quantity"] = total_qty
            existing["buy_price"] = round(total_cost / total_qty, 2)
            existing["amount_invested"] = round(total_cost, 2)
        else:
            self.holdings.append({
                "symbol": symbol,
                "quantity": quantity,
                "buy_price": round(buy_price, 2),
                "buy_date": datetime.now(IST).strftime("%Y-%m-%d"),
                "amount_invested": amount_invested,
            })
            
        logger.info(
            f"[{self.pool_name}] BUY recorded: {symbol} x{quantity} @ ₹{buy_price:.2f} | "
            f"Invested=₹{amount_invested:.2f} | Capital remaining=₹{self.capital_remaining:.2f}"
        )

    def record_sell(self, symbol: str, sell_price: float, pnl: float):
        holding = self._find_holding(symbol)
        if not holding:
            raise RuntimeError(f"[{self.pool_name}] No holding found for '{symbol}'.")

        sell_proceeds = round(holding["quantity"] * sell_price, 2)

        if pnl >= 0:
            self.capital_remaining = round(self.capital_remaining + holding["amount_invested"] + pnl, 2)
            self.profit_booked = round(self.profit_booked + pnl, 2)
        else:
            self.capital_remaining = round(self.capital_remaining + sell_proceeds, 2)
            self.total_losses_taken = round(self.total_losses_taken + abs(pnl), 2)

        self.holdings = [h for h in self.holdings if h["symbol"] != symbol]
        pnl_str = f"+₹{pnl:.2f}" if pnl >= 0 else f"-₹{abs(pnl):.2f}"
        logger.info(
            f"[{self.pool_name}] SELL recorded: {symbol} x{holding['quantity']} @ ₹{sell_price:.2f} | "
            f"P&L={pnl_str} | Capital remaining=₹{self.capital_remaining:.2f}"
        )

    def _find_holding(self, symbol: str) -> dict | None:
        for h in self.holdings:
            if h["symbol"] == symbol:
                return h
        return None

    def to_dict(self) -> dict:
        return {
            "capital_remaining": round(self.capital_remaining, 2),
            "profit_booked": round(self.profit_booked, 2),
            "total_losses_taken": round(self.total_losses_taken, 2),
            "holdings": self.holdings,
        }


class Portfolio:
    """
    Top-level portfolio with two pools mapped directly from Zerodha Kite Live Holdings
    with an automated mock fallback for DRY_RUN configurations.
    """

    STATE_FILE = "state/portfolio_state.json"

    def __init__(self, nifty50: PoolPortfolio, smallcap50: PoolPortfolio,
                 last_updated: str, trading_day_complete: bool,
                 sheets_client: GoogleSheetsClient = None):
        self.nifty50 = nifty50
        self.smallcap50 = smallcap50
        self.last_updated = last_updated
        self.trading_day_complete = trading_day_complete
        self.sheets_client = sheets_client

    @classmethod
    def load(cls, sheets_client: GoogleSheetsClient = None) -> "Portfolio":
        # Track dry run state using a safe local variable context to avoid variable assignment trapping
        is_dry_run = DRY_RUN

        # -------------------------------------------------------------------
        # BRANCH 1: DRY RUN MODE -> Load from Sheets / JSON Mock data
        # -------------------------------------------------------------------
        if is_dry_run:
            logger.info("[DRY_RUN=True] Initializing simulated portfolio tracking from cached states.")
            data = None
            if sheets_client:
                data = sheets_client.load_portfolio_state()
            if not data and os.path.exists(cls.STATE_FILE):
                with open(cls.STATE_FILE, "r") as f:
                    data = json.load(f)

            if not data:
                return cls._create_empty_portfolio(sheets_client)

            n50 = data.get("nifty50", {})
            sc50 = data.get("smallcap50", {})
            return cls(
                nifty50=PoolPortfolio("nifty50", float(n50.get("capital_remaining", NIFTY50_BUDGET)), float(n50.get("profit_booked", 0)), float(n50.get("total_losses_taken", 0)), n50.get("holdings", [])),
                smallcap50=PoolPortfolio("smallcap50", float(sc50.get("capital_remaining", SMALLCAP50_BUDGET)), float(sc50.get("profit_booked", 0)), float(sc50.get("total_losses_taken", 0)), sc50.get("holdings", [])),
                last_updated=data.get("last_updated", ""),
                trading_day_complete=data.get("trading_day_complete", False),
                sheets_client=sheets_client
            )

        # -------------------------------------------------------------------
        # BRANCH 2: LIVE RUN MODE -> Pull directly from Zerodha Kite Broker
        # -------------------------------------------------------------------
        logger.info("[DRY_RUN=False] Querying live exchange positions from Zerodha Kite API...")
        try:
            from broker import get_broker
            broker = get_broker()
            
            # Defensive check: verify the broker client wrapper and the internal kite attribute are initialized
            if not broker or not getattr(broker, "kite", None):
                logger.warning("Broker client wrapper or underlying Kite object not fully initialized. Forcing sequential setup context...")
                broker.connect()
                
            kite_holdings = broker.kite.holdings()
        except Exception as e:
            logger.error(f"Failed to fetch live holdings from Zerodha Kite API: {e}. Falling back to local cache.")
            return cls._load_mock_fallback(sheets_client)

        # Separate historical meta allocations (cumulative historical figures)
        historical_data = {}
        if os.path.exists(cls.STATE_FILE):
            try:
                with open(cls.STATE_FILE, "r") as f:
                    historical_data = json.load(f)
            except Exception:
                pass

        n50_hist = historical_data.get("nifty50", {})
        sc50_hist = historical_data.get("smallcap50", {})

        nifty50_holdings = []
        smallcap50_holdings = []
        n50_invested = 0.0
        sc50_invested = 0.0

        # Sort the flat live holdings list into strategy-specific containers
        for stock in kite_holdings:
            symbol = stock.get("tradingsymbol")
            qty = int(stock.get("quantity", 0))
            
            # Skip positions completely closed out intraday
            if qty <= 0:
                continue
                
            buy_price = float(stock.get("average_price", 0.0))
            amount_invested = round(qty * buy_price, 2)

            parsed_holding = {
                "symbol": symbol,
                "quantity": qty,
                "buy_price": buy_price,
                "buy_date": stock.get("authorized_date", datetime.now(IST).strftime("%Y-%m-%d")),
                "amount_invested": amount_invested
            }

            if symbol in NIFTY50_SYMBOLS:
                nifty50_holdings.append(parsed_holding)
                n50_invested += amount_invested
            elif symbol in NIFTY_SMALLCAP_50_SYMBOLS:
                smallcap50_holdings.append(parsed_holding)
                sc50_invested += amount_invested
            else:
                logger.warning(f"Live holding {symbol} found but does not belong to any pool universe. Skipping assignment.")

        # Dynamically evaluate exact remaining capital metrics
        nifty50_capital = round(max(0.0, NIFTY50_BUDGET - n50_invested), 2)
        smallcap50_capital = round(max(0.0, SMALLCAP50_BUDGET - sc50_invested), 2)

        return cls(
            nifty50=PoolPortfolio(
                pool_name="nifty50",
                capital_remaining=nifty50_capital,
                profit_booked=float(n50_hist.get("profit_booked", 0.0)),
                total_losses_taken=float(n50_hist.get("total_losses_taken", 0.0)),
                holdings=nifty50_holdings
            ),
            smallcap50=PoolPortfolio(
                pool_name="smallcap50",
                capital_remaining=smallcap50_capital,
                profit_booked=float(sc50_hist.get("profit_booked", 0.0)),
                total_losses_taken=float(sc50_hist.get("total_losses_taken", 0.0)),
                holdings=smallcap50_holdings
            ),
            last_updated=datetime.now(IST).isoformat(),
            trading_day_complete=False,
            sheets_client=sheets_client
        )

    @classmethod
    def _load_mock_fallback(cls, sheets_client) -> "Portfolio":
        """Helper method to isolate file fallback logic cleanly without scope cross-contamination."""
        data = None
        if sheets_client:
            data = sheets_client.load_portfolio_state()
        if not data and os.path.exists(cls.STATE_FILE):
            with open(cls.STATE_FILE, "r") as f:
                data = json.load(f)
        if not data:
            return cls._create_empty_portfolio(sheets_client)
        n50 = data.get("nifty50", {})
        sc50 = data.get("smallcap50", {})
        return cls(
            nifty50=PoolPortfolio("nifty50", float(n50.get("capital_remaining", NIFTY50_BUDGET)), float(n50.get("profit_booked", 0)), float(n50.get("total_losses_taken", 0)), n50.get("holdings", [])),
            smallcap50=PoolPortfolio("smallcap50", float(sc50.get("capital_remaining", SMALLCAP50_BUDGET)), float(sc50.get("profit_booked", 0)), float(sc50.get("total_losses_taken", 0)), sc50.get("holdings", [])),
            last_updated=data.get("last_updated", ""),
            trading_day_complete=data.get("trading_day_complete", False),
            sheets_client=sheets_client
        )

    @classmethod
    def _create_empty_portfolio(cls, sheets_client) -> "Portfolio":
        return cls(
            nifty50=PoolPortfolio("nifty50", NIFTY50_BUDGET, 0.0, 0.0, []),
            smallcap50=PoolPortfolio("smallcap50", SMALLCAP50_BUDGET, 0.0, 0.0, []),
            last_updated=datetime.now(IST).isoformat(),
            trading_day_complete=False,
            sheets_client=sheets_client
        )

    def save(self):
        self.last_updated = datetime.now(IST).isoformat()
        state_dict = {
            "nifty50": self.nifty50.to_dict(),
            "smallcap50": self.smallcap50.to_dict(),
            "last_updated": self.last_updated,
            "trading_day_complete": self.trading_day_complete,
        }

        # 1. Save to Google Sheets if client is available
        if self.sheets_client:
            self.sheets_client.save_portfolio_state(state_dict)

        # 2. Always save a local copy as backup
        os.makedirs(os.path.dirname(self.STATE_FILE), exist_ok=True)
        with open(self.STATE_FILE, "w") as f:
            json.dump(state_dict, f, indent=2)
        
        logger.info(
            f"Portfolio saved locally and to Sheets (if enabled): "
            f"nifty50=₹{self.nifty50.capital_remaining:,.2f} "
            f"smallcap50=₹{self.smallcap50.capital_remaining:,.2f}"
        )
