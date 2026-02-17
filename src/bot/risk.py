"""Risk management module for position sizing and daily loss limits."""

from dataclasses import dataclass, field
from datetime import datetime, date
from typing import Optional

import structlog

from bot.config import Settings, get_settings
from bot.ibkr_client import Quote, Position

logger = structlog.get_logger(__name__)


@dataclass
class TradeMetrics:
    """Metrics for a single trade."""

    entry_time: datetime
    exit_time: datetime | None = None
    entry_price: float = 0.0
    exit_price: float = 0.0
    quantity: int = 0
    side: str = "LONG"
    pnl: float = 0.0
    pnl_pct: float = 0.0
    duration_seconds: int = 0
    exit_reason: str = ""  # TP, SL, FLATTEN, MANUAL


@dataclass
class DailyMetrics:
    """Daily trading metrics."""

    date: date
    trades: list[TradeMetrics] = field(default_factory=list)
    total_pnl: float = 0.0
    realized_pnl: float = 0.0
    unrealized_pnl: float = 0.0
    wins: int = 0
    losses: int = 0
    max_drawdown: float = 0.0
    peak_pnl: float = 0.0

    @property
    def trade_count(self) -> int:
        return len(self.trades)

    @property
    def win_rate(self) -> float:
        total = self.wins + self.losses
        return self.wins / total if total > 0 else 0.0

    def add_trade(self, trade: TradeMetrics) -> None:
        """Add completed trade and update metrics."""
        self.trades.append(trade)
        self.realized_pnl += trade.pnl
        self.total_pnl = self.realized_pnl + self.unrealized_pnl

        if trade.pnl > 0:
            self.wins += 1
        elif trade.pnl < 0:
            self.losses += 1

        # Track drawdown
        if self.total_pnl > self.peak_pnl:
            self.peak_pnl = self.total_pnl
        drawdown = self.peak_pnl - self.total_pnl
        if drawdown > self.max_drawdown:
            self.max_drawdown = drawdown


@dataclass
class RiskCheckResult:
    """Result of a risk check."""

    allowed: bool
    reason: str
    details: dict = field(default_factory=dict)


class RiskManager:
    """
    Risk manager for position sizing and loss limits.

    Features:
    - Position sizing based on max EUR amount
    - Daily loss limit (kill switch)
    - Spread/slippage guard
    - Maximum one trade per day enforcement
    """

    def __init__(self, settings: Settings | None = None):
        """Initialize risk manager."""
        self.settings = settings or get_settings()
        self.daily_metrics = DailyMetrics(date=date.today())
        self.current_trade: TradeMetrics | None = None
        self.kill_switch_triggered = False
        self.eur_usd_rate: float = 1.1  # Default, updated at runtime

        # Configuration
        self.max_position_eur = self.settings.trading.max_position_eur
        self.max_daily_loss_eur = self.settings.trading.max_daily_loss_eur
        self.max_spread_pct = self.settings.strategy.max_spread_pct
        self.stop_loss_pct = self.settings.trading.stop_loss_pct
        self.take_profit_pct = self.settings.trading.take_profit_pct

    def reset_for_new_day(self, trade_date: date | None = None) -> None:
        """Reset daily metrics for new trading day."""
        if trade_date is None:
            trade_date = date.today()

        self.daily_metrics = DailyMetrics(date=trade_date)
        self.current_trade = None
        self.kill_switch_triggered = False

        logger.info("risk_manager_reset", date=str(trade_date))

    def set_fx_rate(self, rate: float) -> None:
        """Set EUR/USD exchange rate."""
        self.eur_usd_rate = rate
        logger.info("fx_rate_set", eur_usd=rate)

    def calculate_position_size(self, price: float) -> int:
        """
        Calculate position size in shares based on max EUR amount.

        Args:
            price: Current price per share in USD

        Returns:
            Number of shares to trade (integer)
        """
        if price <= 0:
            return 0

        # Convert EUR to USD
        max_position_usd = self.max_position_eur * self.eur_usd_rate

        # Calculate shares (round down to be conservative)
        shares = int(max_position_usd / price)

        # Minimum 1 share
        shares = max(shares, 1) if shares > 0 else 0

        logger.info(
            "position_size_calculated",
            max_eur=self.max_position_eur,
            max_usd=round(max_position_usd, 2),
            price=round(price, 2),
            shares=shares,
        )

        return shares

    def calculate_stop_loss_price(self, entry_price: float) -> float:
        """Calculate stop-loss price for LONG position."""
        return entry_price * (1 - self.stop_loss_pct / 100)

    def calculate_take_profit_price(self, entry_price: float) -> float:
        """Calculate take-profit price for LONG position."""
        return entry_price * (1 + self.take_profit_pct / 100)

    def check_can_trade(self, quote: Quote | None = None) -> RiskCheckResult:
        """
        Check if trading is allowed based on all risk rules.

        Returns:
            RiskCheckResult with allowed status and reason
        """
        # Check kill switch
        if self.kill_switch_triggered:
            return RiskCheckResult(
                allowed=False,
                reason="kill_switch_triggered",
                details={"daily_loss": self.daily_metrics.total_pnl},
            )

        # Check daily loss limit
        daily_loss_usd = -self.daily_metrics.total_pnl
        max_loss_usd = self.max_daily_loss_eur * self.eur_usd_rate

        if daily_loss_usd >= max_loss_usd:
            self.kill_switch_triggered = True
            logger.critical(
                "kill_switch_triggered",
                daily_loss_usd=round(daily_loss_usd, 2),
                max_loss_usd=round(max_loss_usd, 2),
            )
            return RiskCheckResult(
                allowed=False,
                reason="daily_loss_limit_exceeded",
                details={
                    "daily_loss_usd": round(daily_loss_usd, 2),
                    "max_loss_usd": round(max_loss_usd, 2),
                },
            )

        # Check if already traded today (max 1 trade)
        if self.daily_metrics.trade_count >= 1:
            return RiskCheckResult(
                allowed=False,
                reason="max_daily_trades_reached",
                details={"trade_count": self.daily_metrics.trade_count},
            )

        # Check spread if quote available
        if quote:
            spread_check = self.check_spread(quote)
            if not spread_check.allowed:
                return spread_check

        return RiskCheckResult(allowed=True, reason="all_checks_passed")

    def check_spread(self, quote: Quote) -> RiskCheckResult:
        """Check if spread is acceptable for entry."""
        if quote.spread_pct > self.max_spread_pct:
            return RiskCheckResult(
                allowed=False,
                reason="spread_too_wide",
                details={
                    "spread_pct": round(quote.spread_pct, 4),
                    "max_spread_pct": self.max_spread_pct,
                    "bid": quote.bid,
                    "ask": quote.ask,
                },
            )
        return RiskCheckResult(allowed=True, reason="spread_acceptable")

    def start_trade(
        self,
        entry_price: float,
        quantity: int,
        entry_time: datetime | None = None,
    ) -> TradeMetrics:
        """Record trade entry."""
        if entry_time is None:
            entry_time = datetime.now()

        self.current_trade = TradeMetrics(
            entry_time=entry_time,
            entry_price=entry_price,
            quantity=quantity,
            side="LONG",
        )

        logger.info(
            "trade_started",
            entry_price=round(entry_price, 2),
            quantity=quantity,
            time=entry_time.isoformat(),
        )

        return self.current_trade

    def close_trade(
        self,
        exit_price: float,
        exit_reason: str,
        exit_time: datetime | None = None,
    ) -> TradeMetrics | None:
        """Record trade exit and calculate P&L."""
        if self.current_trade is None:
            logger.warning("no_trade_to_close")
            return None

        if exit_time is None:
            exit_time = datetime.now()

        trade = self.current_trade
        trade.exit_time = exit_time
        trade.exit_price = exit_price
        trade.exit_reason = exit_reason

        # Calculate P&L
        trade.pnl = (exit_price - trade.entry_price) * trade.quantity
        trade.pnl_pct = ((exit_price - trade.entry_price) / trade.entry_price) * 100
        trade.duration_seconds = int((exit_time - trade.entry_time).total_seconds())

        # Add to daily metrics
        self.daily_metrics.add_trade(trade)
        self.current_trade = None

        logger.info(
            "trade_closed",
            exit_price=round(exit_price, 2),
            pnl=round(trade.pnl, 2),
            pnl_pct=round(trade.pnl_pct, 2),
            duration_seconds=trade.duration_seconds,
            exit_reason=exit_reason,
        )

        return trade

    def update_unrealized_pnl(self, current_price: float) -> float:
        """Update unrealized P&L for open position."""
        if self.current_trade is None:
            self.daily_metrics.unrealized_pnl = 0.0
            return 0.0

        unrealized = (current_price - self.current_trade.entry_price) * self.current_trade.quantity
        self.daily_metrics.unrealized_pnl = unrealized
        self.daily_metrics.total_pnl = self.daily_metrics.realized_pnl + unrealized

        # Check if daily loss limit is approaching
        if -self.daily_metrics.total_pnl > self.max_daily_loss_eur * self.eur_usd_rate * 0.8:
            logger.warning(
                "approaching_daily_loss_limit",
                current_loss=round(-self.daily_metrics.total_pnl, 2),
                max_loss=round(self.max_daily_loss_eur * self.eur_usd_rate, 2),
            )

        return unrealized

    def has_open_position(self) -> bool:
        """Check if there's an open position."""
        return self.current_trade is not None

    def should_flatten_on_loss(self, current_price: float) -> bool:
        """Check if position should be flattened due to daily loss limit."""
        if not self.has_open_position():
            return False

        # Calculate potential loss if we exit now
        potential_loss = -(current_price - self.current_trade.entry_price) * self.current_trade.quantity
        total_potential_loss = -self.daily_metrics.realized_pnl + potential_loss

        max_loss_usd = self.max_daily_loss_eur * self.eur_usd_rate

        return total_potential_loss >= max_loss_usd

    def get_metrics(self) -> dict:
        """Get current risk metrics."""
        metrics = {
            "date": str(self.daily_metrics.date),
            "trade_count": self.daily_metrics.trade_count,
            "realized_pnl": round(self.daily_metrics.realized_pnl, 2),
            "unrealized_pnl": round(self.daily_metrics.unrealized_pnl, 2),
            "total_pnl": round(self.daily_metrics.total_pnl, 2),
            "wins": self.daily_metrics.wins,
            "losses": self.daily_metrics.losses,
            "win_rate": round(self.daily_metrics.win_rate * 100, 1),
            "max_drawdown": round(self.daily_metrics.max_drawdown, 2),
            "kill_switch": self.kill_switch_triggered,
            "has_open_position": self.has_open_position(),
        }

        if self.current_trade:
            metrics["current_trade"] = {
                "entry_price": self.current_trade.entry_price,
                "quantity": self.current_trade.quantity,
                "entry_time": self.current_trade.entry_time.isoformat(),
            }

        return metrics


def create_risk_manager(settings: Settings | None = None) -> RiskManager:
    """Factory function to create risk manager."""
    return RiskManager(settings)
