"""VWAP-based intraday strategy for AAPL."""

from dataclasses import dataclass, field
from datetime import datetime, time
from enum import Enum
from typing import List

import numpy as np
import pytz
import structlog

from bot.config import Settings, get_settings
from bot.ibkr_client import Bar, Quote

logger = structlog.get_logger(__name__)


class SignalType(Enum):
    """Trading signal types."""

    NONE = "none"
    LONG = "long"


@dataclass
class Signal:
    """Trading signal with metadata."""

    type: SignalType
    timestamp: datetime
    price: float
    vwap: float
    reason: str
    confidence: float = 0.0  # 0-1 scale

    @property
    def is_valid(self) -> bool:
        """Check if signal is actionable."""
        return self.type != SignalType.NONE


@dataclass
class VWAPData:
    """VWAP calculation data."""

    cumulative_volume: float = 0.0
    cumulative_vwap_volume: float = 0.0
    vwap: float = 0.0
    last_reset_date: datetime | None = None

    def update(self, bar: Bar) -> float:
        """Update VWAP with new bar data."""
        typical_price = (bar.high + bar.low + bar.close) / 3
        self.cumulative_volume += bar.volume
        self.cumulative_vwap_volume += typical_price * bar.volume

        if self.cumulative_volume > 0:
            self.vwap = self.cumulative_vwap_volume / self.cumulative_volume
        else:
            self.vwap = bar.close

        return self.vwap

    def reset(self, date: datetime) -> None:
        """Reset VWAP for new trading day."""
        self.cumulative_volume = 0.0
        self.cumulative_vwap_volume = 0.0
        self.vwap = 0.0
        self.last_reset_date = date
        logger.info("vwap_reset", date=date.isoformat())


class VWAPStrategy:
    """
    VWAP Pullback Strategy for AAPL.

    Entry conditions (LONG only):
    1. Price is above VWAP (trend filter - bullish bias)
    2. Price pulls back to within tolerance of VWAP
    3. Bullish confirmation candle (close > open) or breaks previous high

    Exit:
    - Take profit at +tp_pct%
    - Stop loss at -sl_pct%
    - Force flatten before market close
    """

    def __init__(self, settings: Settings | None = None):
        """Initialize strategy."""
        self.settings = settings or get_settings()
        self.vwap_data = VWAPData()
        self.bars: list[Bar] = []
        self.bars_above_vwap: int = 0
        self.traded_today: bool = False
        self.last_signal_time: datetime | None = None
        self.current_date: datetime | None = None

        # Strategy parameters
        self.pullback_tolerance = self.settings.strategy.vwap_pullback_tolerance
        self.min_bars_above_vwap = self.settings.strategy.min_bars_above_vwap

        # US market timezone
        self.us_tz = pytz.timezone("America/New_York")

    def reset_for_new_day(self, date: datetime | None = None) -> None:
        """Reset strategy state for new trading day."""
        if date is None:
            date = datetime.now(self.us_tz)

        self.vwap_data.reset(date)
        self.bars.clear()
        self.bars_above_vwap = 0
        self.traded_today = False
        self.last_signal_time = None
        self.current_date = date.date() if isinstance(date, datetime) else date

        logger.info("strategy_reset", date=str(self.current_date))

    def add_bar(self, bar: Bar) -> None:
        """Add a new bar and update VWAP."""
        # Check for new trading day
        bar_date = bar.time.date() if bar.time.tzinfo else bar.time.date()
        if self.current_date is None or bar_date != self.current_date:
            self.reset_for_new_day(bar.time)

        # Update VWAP
        vwap = self.vwap_data.update(bar)
        bar.vwap = vwap

        # Track bars above VWAP
        if bar.close > vwap:
            self.bars_above_vwap += 1
        else:
            self.bars_above_vwap = 0

        self.bars.append(bar)

        logger.debug(
            "bar_added",
            time=bar.time.isoformat(),
            close=bar.close,
            vwap=round(vwap, 2),
            bars_above_vwap=self.bars_above_vwap,
        )

    def calculate_vwap_from_bars(self, bars: list[Bar]) -> list[float]:
        """Calculate VWAP series from historical bars."""
        vwaps = []
        cum_volume = 0.0
        cum_vwap_volume = 0.0

        for bar in bars:
            typical_price = (bar.high + bar.low + bar.close) / 3
            cum_volume += bar.volume
            cum_vwap_volume += typical_price * bar.volume

            if cum_volume > 0:
                vwap = cum_vwap_volume / cum_volume
            else:
                vwap = bar.close

            vwaps.append(vwap)
            bar.vwap = vwap

        return vwaps

    def get_signal(self, quote: Quote | None = None) -> Signal:
        """
        Generate trading signal based on current conditions.

        Returns a Signal object with type LONG or NONE.
        """
        now = datetime.now(self.us_tz)

        # Check if already traded today
        if self.traded_today:
            return Signal(
                type=SignalType.NONE,
                timestamp=now,
                price=0,
                vwap=self.vwap_data.vwap,
                reason="already_traded_today",
            )

        # Need minimum bars for analysis
        if len(self.bars) < self.min_bars_above_vwap + 2:
            return Signal(
                type=SignalType.NONE,
                timestamp=now,
                price=0,
                vwap=self.vwap_data.vwap,
                reason="insufficient_bars",
            )

        current_bar = self.bars[-1]
        prev_bar = self.bars[-2]
        vwap = self.vwap_data.vwap

        if vwap <= 0:
            return Signal(
                type=SignalType.NONE,
                timestamp=now,
                price=current_bar.close,
                vwap=vwap,
                reason="invalid_vwap",
            )

        # Use quote price if available, otherwise bar close
        current_price = quote.last if quote else current_bar.close

        # Calculate distance from VWAP
        distance_from_vwap = (current_price - vwap) / vwap

        # Check conditions for LONG entry
        signal_checks = self._check_long_conditions(
            current_bar, prev_bar, current_price, vwap, distance_from_vwap
        )

        if signal_checks["valid"]:
            confidence = self._calculate_confidence(current_bar, vwap, distance_from_vwap)
            return Signal(
                type=SignalType.LONG,
                timestamp=now,
                price=current_price,
                vwap=vwap,
                reason=signal_checks["reason"],
                confidence=confidence,
            )

        return Signal(
            type=SignalType.NONE,
            timestamp=now,
            price=current_price,
            vwap=vwap,
            reason=signal_checks["reason"],
        )

    def _check_long_conditions(
        self,
        current_bar: Bar,
        prev_bar: Bar,
        current_price: float,
        vwap: float,
        distance_from_vwap: float,
    ) -> dict:
        """Check all conditions for a LONG entry."""
        # Condition 1: Price above VWAP (trend filter)
        if current_price <= vwap:
            return {"valid": False, "reason": "price_below_vwap"}

        # Condition 2: Recent trend was bullish (bars above VWAP)
        if self.bars_above_vwap < self.min_bars_above_vwap:
            return {"valid": False, "reason": "insufficient_trend_confirmation"}

        # Condition 3: Pullback near VWAP
        # Price should be within tolerance of VWAP
        if distance_from_vwap > self.pullback_tolerance * 3:
            return {"valid": False, "reason": "too_far_from_vwap"}

        # Check if we had a pullback (previous bar was closer to VWAP)
        prev_distance = (prev_bar.close - vwap) / vwap if vwap > 0 else float("inf")
        is_pullback = prev_distance <= self.pullback_tolerance

        if not is_pullback:
            return {"valid": False, "reason": "no_pullback_to_vwap"}

        # Condition 4: Confirmation - bullish candle or break of high
        is_bullish_candle = current_bar.close > current_bar.open
        breaks_prev_high = current_bar.high > prev_bar.high

        if not (is_bullish_candle or breaks_prev_high):
            return {"valid": False, "reason": "no_bullish_confirmation"}

        reason = "pullback_bounce" if is_bullish_candle else "break_of_high"
        return {"valid": True, "reason": reason}

    def _calculate_confidence(
        self, bar: Bar, vwap: float, distance_from_vwap: float
    ) -> float:
        """Calculate confidence score for the signal (0-1)."""
        confidence = 0.5  # Base confidence

        # Higher volume = higher confidence
        if len(self.bars) > 10:
            avg_volume = np.mean([b.volume for b in self.bars[-10:]])
            if bar.volume > avg_volume * 1.5:
                confidence += 0.2
            elif bar.volume > avg_volume:
                confidence += 0.1

        # Stronger bullish candle = higher confidence
        candle_body = abs(bar.close - bar.open)
        candle_range = bar.high - bar.low
        if candle_range > 0 and candle_body / candle_range > 0.6:
            confidence += 0.1

        # Closer to VWAP = higher confidence
        if distance_from_vwap < self.pullback_tolerance:
            confidence += 0.1

        return min(confidence, 1.0)

    def mark_traded(self) -> None:
        """Mark that a trade was executed today."""
        self.traded_today = True
        self.last_signal_time = datetime.now(self.us_tz)
        logger.info("trade_marked", time=self.last_signal_time.isoformat())

    def get_vwap(self) -> float:
        """Get current VWAP value."""
        return self.vwap_data.vwap

    def get_stats(self) -> dict:
        """Get current strategy statistics."""
        return {
            "vwap": round(self.vwap_data.vwap, 2),
            "bars_count": len(self.bars),
            "bars_above_vwap": self.bars_above_vwap,
            "traded_today": self.traded_today,
            "current_date": str(self.current_date),
            "last_price": self.bars[-1].close if self.bars else None,
        }


def create_strategy(settings: Settings | None = None) -> VWAPStrategy:
    """Factory function to create strategy instance."""
    return VWAPStrategy(settings)
