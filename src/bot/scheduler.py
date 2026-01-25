"""Trading schedule management with timezone support."""

import asyncio
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from enum import Enum
from typing import Callable, Awaitable

import pytz
import structlog

from bot.config import Settings, get_settings

logger = structlog.get_logger(__name__)


class MarketState(Enum):
    """Market state enum."""

    CLOSED = "closed"
    PRE_MARKET = "pre_market"
    OPEN = "open"
    CLOSING = "closing"  # Near end of trading window
    POST_MARKET = "post_market"


@dataclass
class TradingWindow:
    """Trading window configuration."""

    start_time: time
    end_time: time
    flatten_time: time
    timezone: pytz.BaseTzInfo

    @classmethod
    def from_settings(cls, settings: Settings) -> "TradingWindow":
        """Create trading window from settings."""
        tz = pytz.timezone(settings.schedule.timezone)

        def parse_time(time_str: str) -> time:
            parts = time_str.split(":")
            return time(int(parts[0]), int(parts[1]))

        return cls(
            start_time=parse_time(settings.schedule.trading_start),
            end_time=parse_time(settings.schedule.trading_end),
            flatten_time=parse_time(settings.schedule.force_flatten_time),
            timezone=tz,
        )


class TradingScheduler:
    """
    Manages trading schedule and market state.

    Handles:
    - Trading window enforcement
    - Timezone conversion (Europe/Zurich <-> US/Eastern)
    - DST handling
    - Force flatten before close
    - Market holiday detection (basic)
    """

    def __init__(self, settings: Settings | None = None):
        """Initialize scheduler."""
        self.settings = settings or get_settings()
        self.window = TradingWindow.from_settings(self.settings)
        self.local_tz = self.window.timezone
        self.us_tz = pytz.timezone("America/New_York")

        self._running = False
        self._flatten_callback: Callable[[], Awaitable[None]] | None = None
        self._flatten_triggered = False

        logger.info(
            "scheduler_initialized",
            timezone=str(self.local_tz),
            trading_start=str(self.window.start_time),
            trading_end=str(self.window.end_time),
            flatten_time=str(self.window.flatten_time),
        )

    def set_flatten_callback(self, callback: Callable[[], Awaitable[None]]) -> None:
        """Set callback to be called when flatten is triggered."""
        self._flatten_callback = callback

    def now_local(self) -> datetime:
        """Get current time in local timezone."""
        return datetime.now(self.local_tz)

    def now_us(self) -> datetime:
        """Get current time in US Eastern timezone."""
        return datetime.now(self.us_tz)

    def get_market_state(self) -> MarketState:
        """Get current market state based on time."""
        now = self.now_local()
        current_time = now.time()

        # Check if weekend
        if now.weekday() >= 5:  # Saturday = 5, Sunday = 6
            return MarketState.CLOSED

        # Check times
        if current_time < self.window.start_time:
            return MarketState.PRE_MARKET
        elif current_time >= self.window.flatten_time:
            return MarketState.POST_MARKET
        elif current_time >= self.window.end_time:
            return MarketState.CLOSING
        else:
            return MarketState.OPEN

    def is_trading_allowed(self) -> bool:
        """Check if trading is currently allowed."""
        state = self.get_market_state()
        return state == MarketState.OPEN

    def should_flatten(self) -> bool:
        """Check if position should be flattened (near close)."""
        state = self.get_market_state()
        return state in (MarketState.CLOSING, MarketState.POST_MARKET)

    def time_until_open(self) -> timedelta:
        """Get time until trading window opens."""
        now = self.now_local()
        current_time = now.time()

        if current_time >= self.window.start_time:
            # Already past start, check for next day
            next_start = datetime.combine(
                now.date() + timedelta(days=1),
                self.window.start_time,
            )
        else:
            next_start = datetime.combine(now.date(), self.window.start_time)

        next_start = self.local_tz.localize(next_start)

        # Skip weekends
        while next_start.weekday() >= 5:
            next_start += timedelta(days=1)

        return next_start - now

    def time_until_close(self) -> timedelta:
        """Get time until trading window closes."""
        now = self.now_local()
        current_time = now.time()

        if current_time >= self.window.end_time:
            return timedelta(0)

        close_dt = datetime.combine(now.date(), self.window.end_time)
        close_dt = self.local_tz.localize(close_dt)

        return close_dt - now

    def time_until_flatten(self) -> timedelta:
        """Get time until force flatten."""
        now = self.now_local()
        current_time = now.time()

        if current_time >= self.window.flatten_time:
            return timedelta(0)

        flatten_dt = datetime.combine(now.date(), self.window.flatten_time)
        flatten_dt = self.local_tz.localize(flatten_dt)

        return flatten_dt - now

    def get_us_market_times(self) -> dict:
        """Get US market times for today."""
        now_us = self.now_us()
        today = now_us.date()

        # Standard US market hours
        market_open = self.us_tz.localize(
            datetime.combine(today, time(9, 30))
        )
        market_close = self.us_tz.localize(
            datetime.combine(today, time(16, 0))
        )

        # Convert to local timezone
        local_open = market_open.astimezone(self.local_tz)
        local_close = market_close.astimezone(self.local_tz)

        return {
            "us_open": market_open,
            "us_close": market_close,
            "local_open": local_open,
            "local_close": local_close,
            "us_timezone": str(self.us_tz),
            "local_timezone": str(self.local_tz),
        }

    def is_us_market_open(self) -> bool:
        """Check if US market is currently open."""
        now_us = self.now_us()

        # Weekend check
        if now_us.weekday() >= 5:
            return False

        # Time check
        market_open = time(9, 30)
        market_close = time(16, 0)
        current_time = now_us.time()

        return market_open <= current_time < market_close

    async def run_schedule_loop(
        self,
        on_market_open: Callable[[], Awaitable[None]] | None = None,
        on_market_close: Callable[[], Awaitable[None]] | None = None,
        on_flatten: Callable[[], Awaitable[None]] | None = None,
        tick_interval: float = 1.0,
    ) -> None:
        """
        Run the schedule monitoring loop.

        Args:
            on_market_open: Callback when market opens
            on_market_close: Callback when market closes
            on_flatten: Callback when flatten time is reached
            tick_interval: How often to check (seconds)
        """
        self._running = True
        self._flatten_triggered = False
        last_state = self.get_market_state()

        logger.info("schedule_loop_started")

        while self._running:
            current_state = self.get_market_state()

            # Detect state transitions
            if current_state != last_state:
                logger.info(
                    "market_state_changed",
                    previous=last_state.value,
                    current=current_state.value,
                )

                if current_state == MarketState.OPEN and on_market_open:
                    await on_market_open()

                if current_state == MarketState.CLOSING and on_market_close:
                    await on_market_close()

            # Check for flatten time
            if self.should_flatten() and not self._flatten_triggered:
                self._flatten_triggered = True
                logger.warning("flatten_time_reached")
                if on_flatten:
                    await on_flatten()
                elif self._flatten_callback:
                    await self._flatten_callback()

            last_state = current_state
            await asyncio.sleep(tick_interval)

        logger.info("schedule_loop_stopped")

    def stop(self) -> None:
        """Stop the schedule loop."""
        self._running = False

    async def wait_for_market_open(self) -> None:
        """Wait until market opens."""
        while not self.is_trading_allowed():
            wait_time = self.time_until_open()
            if wait_time.total_seconds() > 60:
                logger.info(
                    "waiting_for_market_open",
                    time_until_open=str(wait_time).split(".")[0],
                )
                # Sleep in chunks to allow interruption
                await asyncio.sleep(min(wait_time.total_seconds(), 60))
            else:
                await asyncio.sleep(1)

    def get_schedule_info(self) -> dict:
        """Get current schedule information."""
        return {
            "market_state": self.get_market_state().value,
            "trading_allowed": self.is_trading_allowed(),
            "should_flatten": self.should_flatten(),
            "time_until_open": str(self.time_until_open()).split(".")[0],
            "time_until_close": str(self.time_until_close()).split(".")[0],
            "time_until_flatten": str(self.time_until_flatten()).split(".")[0],
            "us_market_open": self.is_us_market_open(),
            "local_time": self.now_local().isoformat(),
            "us_time": self.now_us().isoformat(),
        }


def create_scheduler(settings: Settings | None = None) -> TradingScheduler:
    """Factory function to create scheduler."""
    return TradingScheduler(settings)
