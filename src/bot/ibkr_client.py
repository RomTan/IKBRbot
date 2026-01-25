"""Interactive Brokers client for connection, market data, and order management."""

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Callable

import ib_async as ib
import pytz
import structlog

from bot.config import Settings, get_settings

logger = structlog.get_logger(__name__)


@dataclass
class Bar:
    """Represents a single price bar."""

    time: datetime
    open: float
    high: float
    low: float
    close: float
    volume: int
    vwap: float | None = None

    @classmethod
    def from_ib_bar(cls, bar: ib.BarData) -> "Bar":
        """Create Bar from IB BarData."""
        return cls(
            time=bar.date if isinstance(bar.date, datetime) else datetime.now(),
            open=bar.open,
            high=bar.high,
            low=bar.low,
            close=bar.close,
            volume=int(bar.volume),
        )


@dataclass
class Quote:
    """Current bid/ask quote."""

    bid: float
    ask: float
    bid_size: int
    ask_size: int
    last: float
    last_size: int

    @property
    def mid(self) -> float:
        """Mid price."""
        return (self.bid + self.ask) / 2

    @property
    def spread(self) -> float:
        """Bid-ask spread."""
        return self.ask - self.bid

    @property
    def spread_pct(self) -> float:
        """Spread as percentage of mid price."""
        if self.mid <= 0:
            return float("inf")
        return (self.spread / self.mid) * 100


@dataclass
class Position:
    """Current position information."""

    symbol: str
    quantity: float
    avg_cost: float
    market_value: float
    unrealized_pnl: float
    realized_pnl: float


@dataclass
class AccountInfo:
    """Account information."""

    account_id: str
    net_liquidation: float
    available_funds: float
    buying_power: float
    currency: str
    is_paper: bool


class IBKRClient:
    """Client for Interactive Brokers API using ib_async."""

    def __init__(self, settings: Settings | None = None):
        """Initialize IBKR client."""
        self.settings = settings or get_settings()
        self.ib = ib.IB()
        self._connected = False
        self._contract: ib.Stock | None = None
        self._bars: list[Bar] = []
        self._quote: Quote | None = None
        self._positions: dict[str, Position] = {}
        self._account_info: AccountInfo | None = None
        self._bar_callbacks: list[Callable[[Bar], None]] = []
        self._quote_callbacks: list[Callable[[Quote], None]] = []
        self._reconnect_task: asyncio.Task | None = None
        self._streaming = False

        # Event handlers
        self.ib.disconnectedEvent += self._on_disconnect
        self.ib.errorEvent += self._on_error

    @property
    def connected(self) -> bool:
        """Check if connected to IBKR."""
        return self._connected and self.ib.isConnected()

    @property
    def contract(self) -> ib.Stock | None:
        """Get the qualified AAPL contract."""
        return self._contract

    @property
    def bars(self) -> list[Bar]:
        """Get historical bars."""
        return self._bars.copy()

    @property
    def quote(self) -> Quote | None:
        """Get current quote."""
        return self._quote

    @property
    def account_info(self) -> AccountInfo | None:
        """Get account information."""
        return self._account_info

    def get_position(self, symbol: str = "AAPL") -> Position | None:
        """Get position for symbol."""
        return self._positions.get(symbol)

    async def connect(self) -> bool:
        """Connect to TWS/IB Gateway."""
        cfg = self.settings.ibkr
        logger.info(
            "connecting_to_ibkr",
            host=cfg.host,
            port=cfg.port,
            client_id=cfg.client_id,
            paper_mode=cfg.paper,
        )

        try:
            await self.ib.connectAsync(
                host=cfg.host,
                port=cfg.port,
                clientId=cfg.client_id,
                timeout=cfg.timeout,
                readonly=False,
            )
            self._connected = True
            logger.info("connected_to_ibkr")

            # Qualify AAPL contract
            await self._qualify_contract()

            # Get account info
            await self._update_account_info()

            # Verify paper mode
            if self._account_info:
                is_paper = self._account_info.is_paper
                if cfg.paper and not is_paper:
                    logger.error(
                        "paper_mode_mismatch",
                        configured="paper",
                        actual="live",
                    )
                    raise ValueError(
                        "Configured for paper trading but connected to live account! "
                        "Check IB_PAPER and IB_PORT settings."
                    )

            return True

        except Exception as e:
            logger.error("connection_failed", error=str(e))
            self._connected = False
            return False

    async def disconnect(self) -> None:
        """Disconnect from IBKR."""
        if self._reconnect_task:
            self._reconnect_task.cancel()
            self._reconnect_task = None

        if self.ib.isConnected():
            self.ib.disconnect()
        self._connected = False
        self._streaming = False
        logger.info("disconnected_from_ibkr")

    async def _qualify_contract(self) -> None:
        """Qualify the AAPL stock contract."""
        # AAPL on SMART routing with USD currency
        contract = ib.Stock("AAPL", "SMART", "USD")

        # Qualify to get full contract details
        qualified = await self.ib.qualifyContractsAsync(contract)
        if not qualified:
            raise ValueError("Failed to qualify AAPL contract")

        self._contract = qualified[0]
        logger.info(
            "contract_qualified",
            symbol=self._contract.symbol,
            exchange=self._contract.exchange,
            currency=self._contract.currency,
            con_id=self._contract.conId,
        )

    async def _update_account_info(self) -> None:
        """Update account information."""
        account_id = self.settings.ibkr.account

        # If no account specified, get managed accounts
        if not account_id:
            accounts = self.ib.managedAccounts()
            if accounts:
                account_id = accounts[0]
                logger.info("using_account", account_id=account_id)
            else:
                logger.warning("no_accounts_found")
                return

        # Request account summary
        summary = await self.ib.accountSummaryAsync(account_id)
        if not summary:
            logger.warning("no_account_summary")
            return

        # Parse summary into dict
        values = {item.tag: item.value for item in summary}
        currency = values.get("Currency", "USD")

        # Check if paper account (paper accounts start with 'D')
        is_paper = account_id.startswith("D")

        self._account_info = AccountInfo(
            account_id=account_id,
            net_liquidation=float(values.get("NetLiquidation", 0)),
            available_funds=float(values.get("AvailableFunds", 0)),
            buying_power=float(values.get("BuyingPower", 0)),
            currency=currency,
            is_paper=is_paper,
        )

        logger.info(
            "account_info_updated",
            account_id=self._account_info.account_id,
            net_liquidation=self._account_info.net_liquidation,
            is_paper=self._account_info.is_paper,
        )

    async def update_positions(self) -> dict[str, Position]:
        """Update and return current positions."""
        positions = await self.ib.reqPositionsAsync()
        self._positions.clear()

        for pos in positions:
            if pos.contract.symbol == "AAPL":
                self._positions["AAPL"] = Position(
                    symbol="AAPL",
                    quantity=pos.position,
                    avg_cost=pos.avgCost,
                    market_value=pos.position * pos.avgCost,
                    unrealized_pnl=0,  # Updated via PnL subscription
                    realized_pnl=0,
                )

        return self._positions

    async def get_historical_bars(
        self,
        duration: str = "1 D",
        bar_size: str = "1 min",
        what_to_show: str = "TRADES",
    ) -> list[Bar]:
        """Fetch historical bars."""
        if not self._contract:
            raise ValueError("Contract not qualified")

        logger.debug(
            "requesting_historical_bars",
            duration=duration,
            bar_size=bar_size,
        )

        bars = await self.ib.reqHistoricalDataAsync(
            self._contract,
            endDateTime="",
            durationStr=duration,
            barSizeSetting=bar_size,
            whatToShow=what_to_show,
            useRTH=True,  # Regular trading hours only
            formatDate=2,  # UTC timestamps
        )

        self._bars = [Bar.from_ib_bar(b) for b in bars]
        logger.info("historical_bars_received", count=len(self._bars))
        return self._bars

    async def start_realtime_bars(self) -> None:
        """Start streaming real-time 5-second bars."""
        if not self._contract:
            raise ValueError("Contract not qualified")

        if self._streaming:
            logger.warning("already_streaming")
            return

        logger.info("starting_realtime_bars")

        # Request real-time bars (5-second bars)
        bars = self.ib.reqRealTimeBars(
            self._contract,
            barSize=5,
            whatToShow="TRADES",
            useRTH=True,
        )

        def on_bar_update(bars, hasNewBar):
            """Handle new bar data."""
            if hasNewBar and len(bars) > 0:
                bar = Bar.from_ib_bar(bars[-1])
                self._bars.append(bar)
                for callback in self._bar_callbacks:
                    try:
                        callback(bar)
                    except Exception as e:
                        logger.error("bar_callback_error", error=str(e))

        bars.updateEvent += on_bar_update
        self._streaming = True

    async def start_market_data(self) -> None:
        """Start streaming market data (quotes)."""
        if not self._contract:
            raise ValueError("Contract not qualified")

        logger.info("starting_market_data")

        # Request market data
        ticker = self.ib.reqMktData(self._contract, "", False, False)

        def on_tick():
            """Handle tick update."""
            if ticker.bid and ticker.ask:
                self._quote = Quote(
                    bid=ticker.bid,
                    ask=ticker.ask,
                    bid_size=int(ticker.bidSize or 0),
                    ask_size=int(ticker.askSize or 0),
                    last=ticker.last or ticker.bid,
                    last_size=int(ticker.lastSize or 0),
                )
                for callback in self._quote_callbacks:
                    try:
                        callback(self._quote)
                    except Exception as e:
                        logger.error("quote_callback_error", error=str(e))

        ticker.updateEvent += on_tick

    def on_bar(self, callback: Callable[[Bar], None]) -> None:
        """Register callback for new bars."""
        self._bar_callbacks.append(callback)

    def on_quote(self, callback: Callable[[Quote], None]) -> None:
        """Register callback for quote updates."""
        self._quote_callbacks.append(callback)

    async def get_fx_rate(self, from_currency: str = "EUR", to_currency: str = "USD") -> float:
        """Get FX rate for currency conversion."""
        if from_currency == to_currency:
            return 1.0

        # Create forex pair
        pair = f"{from_currency}.{to_currency}"
        contract = ib.Forex(pair)

        try:
            qualified = await self.ib.qualifyContractsAsync(contract)
            if not qualified:
                logger.warning("fx_contract_not_qualified", pair=pair)
                return 1.1  # Default EUR/USD rate

            ticker = self.ib.reqMktData(qualified[0], "", False, False)
            await asyncio.sleep(2)  # Wait for data

            if ticker.bid and ticker.ask:
                rate = (ticker.bid + ticker.ask) / 2
            elif ticker.last:
                rate = ticker.last
            else:
                rate = 1.1  # Default

            self.ib.cancelMktData(qualified[0])
            logger.info("fx_rate", pair=pair, rate=rate)
            return rate

        except Exception as e:
            logger.warning("fx_rate_error", error=str(e))
            return 1.1  # Default EUR/USD rate

    def _on_disconnect(self) -> None:
        """Handle disconnection event."""
        logger.warning("disconnected_from_ibkr")
        self._connected = False
        self._streaming = False

        # Start reconnection task if we should reconnect
        if self.settings.ibkr.reconnect_attempts > 0:
            self._reconnect_task = asyncio.create_task(self._reconnect())

    async def _reconnect(self) -> None:
        """Attempt to reconnect to IBKR."""
        attempts = 0
        max_attempts = self.settings.ibkr.reconnect_attempts

        while attempts < max_attempts and not self._connected:
            attempts += 1
            wait_time = 2 ** attempts  # Exponential backoff

            logger.info(
                "reconnection_attempt",
                attempt=attempts,
                max_attempts=max_attempts,
                wait_time=wait_time,
            )

            await asyncio.sleep(wait_time)

            try:
                success = await self.connect()
                if success:
                    logger.info("reconnection_successful")
                    return
            except Exception as e:
                logger.error("reconnection_failed", error=str(e))

        logger.error("reconnection_exhausted", attempts=attempts)

    def _on_error(
        self,
        reqId: int,
        errorCode: int,
        errorString: str,
        contract: ib.Contract | None,
    ) -> None:
        """Handle error events."""
        # Ignore non-critical errors
        non_critical_codes = {2104, 2106, 2158, 2119}  # Data farm messages
        if errorCode in non_critical_codes:
            logger.debug("ibkr_info", code=errorCode, message=errorString)
            return

        logger.error(
            "ibkr_error",
            req_id=reqId,
            code=errorCode,
            message=errorString,
            contract=str(contract) if contract else None,
        )


async def create_client(settings: Settings | None = None) -> IBKRClient:
    """Create and connect an IBKR client."""
    client = IBKRClient(settings)
    connected = await client.connect()
    if not connected:
        raise ConnectionError("Failed to connect to IBKR")
    return client
