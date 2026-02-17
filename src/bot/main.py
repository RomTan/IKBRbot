#!/usr/bin/env python3
"""
AAPL Intraday Trading Bot for Interactive Brokers.

This bot implements a VWAP pullback strategy for AAPL with:
- Single trade per day limit
- Bracket orders (entry + TP + SL)
- Automatic position flattening before market close
- Risk management with daily loss limits

Usage:
    python -m bot.main [--paper|--live] [--dry-run]
"""

import argparse
import asyncio
import os
import signal
import sys
from datetime import datetime
from pathlib import Path

# Add src to path for imports
sys.path.insert(0, str(Path(__file__).parent.parent))

from dotenv import load_dotenv
import structlog

from bot.config import Settings, load_settings, get_settings
from bot.logger import setup_logging, get_logger
from bot.ibkr_client import IBKRClient, Bar, Quote
from bot.strategy import VWAPStrategy, SignalType, create_strategy
from bot.risk import RiskManager, create_risk_manager
from bot.execution import ExecutionManager, create_execution_manager, OrderStatus
from bot.scheduler import TradingScheduler, MarketState, create_scheduler


class TradingBot:
    """
    Main trading bot orchestrating all components.

    Components:
    - IBKRClient: Connection and market data
    - VWAPStrategy: Signal generation
    - RiskManager: Position sizing and loss limits
    - ExecutionManager: Order management
    - TradingScheduler: Time-based controls
    """

    def __init__(self, settings: Settings, dry_run: bool = False):
        """Initialize trading bot."""
        self.settings = settings
        self.dry_run = dry_run
        self.logger = get_logger("TradingBot")

        # Components (initialized on startup)
        self.client: IBKRClient | None = None
        self.strategy: VWAPStrategy | None = None
        self.risk_manager: RiskManager | None = None
        self.execution: ExecutionManager | None = None
        self.scheduler: TradingScheduler | None = None

        # State
        self._running = False
        self._shutdown_event = asyncio.Event()

    async def startup(self) -> bool:
        """Initialize all components and connect to IBKR."""
        self.logger.info(
            "starting_bot",
            paper_mode=self.settings.ibkr.paper,
            dry_run=self.dry_run,
            symbol=self.settings.trading.symbol,
        )

        # Validate paper mode consistency
        try:
            self.settings.validate_paper_mode()
        except ValueError as e:
            self.logger.error("config_validation_failed", error=str(e))
            return False

        # Initialize components
        self.strategy = create_strategy(self.settings)
        self.risk_manager = create_risk_manager(self.settings)
        self.scheduler = create_scheduler(self.settings)

        # Connect to IBKR
        self.client = IBKRClient(self.settings)
        try:
            connected = await self.client.connect()
            if not connected:
                self.logger.error("ibkr_connection_failed")
                return False
        except Exception as e:
            self.logger.error("ibkr_connection_error", error=str(e))
            return False

        # Verify account
        if self.client.account_info:
            self.logger.info(
                "account_verified",
                account_id=self.client.account_info.account_id,
                is_paper=self.client.account_info.is_paper,
                net_liquidation=self.client.account_info.net_liquidation,
            )

            # Safety check: refuse to run live if configured for paper
            if self.settings.ibkr.paper and not self.client.account_info.is_paper:
                self.logger.error(
                    "SAFETY_VIOLATION: Configured for paper but connected to live account!"
                )
                await self.client.disconnect()
                return False

        # Get FX rate for EUR -> USD conversion
        fx_rate = await self.client.get_fx_rate("EUR", "USD")
        self.risk_manager.set_fx_rate(fx_rate)

        # Initialize execution manager
        self.execution = create_execution_manager(self.client, self.settings)

        # Set up flatten callback
        self.scheduler.set_flatten_callback(self._handle_flatten)

        self.logger.info("bot_startup_complete")
        return True

    async def shutdown(self) -> None:
        """Gracefully shutdown the bot."""
        self.logger.info("shutting_down")
        self._running = False
        self._shutdown_event.set()

        # Flatten any open position
        if self.execution and self.risk_manager and self.risk_manager.has_open_position():
            self.logger.warning("flattening_on_shutdown")
            await self._flatten_position("SHUTDOWN")

        # Disconnect from IBKR
        if self.client:
            await self.client.disconnect()

        # Stop scheduler
        if self.scheduler:
            self.scheduler.stop()

        self.logger.info("shutdown_complete")

    async def run(self) -> None:
        """Run the main trading loop."""
        if not self.client or not self.strategy or not self.scheduler:
            self.logger.error("bot_not_initialized")
            return

        self._running = True
        self.logger.info("starting_main_loop")

        # Print schedule info
        schedule_info = self.scheduler.get_schedule_info()
        self.logger.info("schedule_info", **schedule_info)

        # Wait for market to open if needed
        if not self.scheduler.is_trading_allowed():
            self.logger.info("waiting_for_market_open")
            await self.scheduler.wait_for_market_open()

        # Reset for new day
        self.strategy.reset_for_new_day()
        self.risk_manager.reset_for_new_day()

        # Fetch historical bars
        try:
            bars = await self.client.get_historical_bars(
                duration="1 D",
                bar_size="1 min",
            )
            for bar in bars:
                self.strategy.add_bar(bar)
            self.logger.info("historical_bars_loaded", count=len(bars))
        except Exception as e:
            self.logger.error("historical_bars_error", error=str(e))

        # Start market data streaming
        await self.client.start_market_data()
        self.client.on_bar(self._on_bar)
        self.client.on_quote(self._on_quote)

        # Main loop
        last_signal_check = datetime.now()
        signal_check_interval = 60  # Check signal every minute

        while self._running:
            try:
                # Check market state
                state = self.scheduler.get_market_state()

                if state == MarketState.CLOSED:
                    self.logger.info("market_closed_sleeping")
                    await asyncio.sleep(60)
                    continue

                if state in (MarketState.CLOSING, MarketState.POST_MARKET):
                    await self._handle_flatten()
                    break

                # Check if we can trade
                risk_check = self.risk_manager.check_can_trade(self.client.quote)
                if not risk_check.allowed:
                    self.logger.debug(
                        "trading_not_allowed",
                        reason=risk_check.reason,
                        details=risk_check.details,
                    )
                    await asyncio.sleep(1)
                    continue

                # Check for signal (rate limited)
                now = datetime.now()
                if (now - last_signal_check).total_seconds() >= signal_check_interval:
                    last_signal_check = now
                    await self._check_and_execute_signal()

                # Update unrealized PnL if in position
                if self.risk_manager.has_open_position() and self.client.quote:
                    self.risk_manager.update_unrealized_pnl(self.client.quote.last)

                    # Check daily loss limit
                    if self.risk_manager.should_flatten_on_loss(self.client.quote.last):
                        self.logger.warning("daily_loss_limit_reached_flattening")
                        await self._flatten_position("DAILY_LOSS_LIMIT")

                await asyncio.sleep(1)

            except asyncio.CancelledError:
                self.logger.info("main_loop_cancelled")
                break
            except Exception as e:
                self.logger.error("main_loop_error", error=str(e))
                await asyncio.sleep(5)

        self.logger.info("main_loop_ended")

    async def _check_and_execute_signal(self) -> None:
        """Check for trading signal and execute if valid."""
        if not self.strategy or not self.risk_manager or not self.execution:
            return

        # Get signal
        signal = self.strategy.get_signal(self.client.quote)

        if not signal.is_valid:
            self.logger.debug(
                "no_signal",
                reason=signal.reason,
                price=round(signal.price, 2),
                vwap=round(signal.vwap, 2),
            )
            return

        self.logger.info(
            "signal_generated",
            type=signal.type.value,
            reason=signal.reason,
            price=round(signal.price, 2),
            vwap=round(signal.vwap, 2),
            confidence=round(signal.confidence, 2),
        )

        # Final risk check
        risk_check = self.risk_manager.check_can_trade(self.client.quote)
        if not risk_check.allowed:
            self.logger.warning(
                "trade_blocked_by_risk",
                reason=risk_check.reason,
            )
            return

        # Calculate position size
        entry_price = signal.price
        quantity = self.risk_manager.calculate_position_size(entry_price)

        if quantity <= 0:
            self.logger.warning("position_size_zero")
            return

        # Calculate bracket prices
        sl_price = self.risk_manager.calculate_stop_loss_price(entry_price)
        tp_price = self.risk_manager.calculate_take_profit_price(entry_price)

        self.logger.info(
            "preparing_bracket_order",
            entry_price=round(entry_price, 2),
            stop_loss=round(sl_price, 2),
            take_profit=round(tp_price, 2),
            quantity=quantity,
        )

        if self.dry_run:
            self.logger.info("DRY_RUN: Would place bracket order")
            self.strategy.mark_traded()
            return

        # Place bracket order
        use_market = self.settings.trading.entry_order_type == "MARKET"

        # Apply limit offset if using limit order
        if not use_market:
            offset = entry_price * (self.settings.trading.limit_offset_pct / 100)
            entry_price = entry_price + offset  # Slightly above current for limit buy

        bracket = await self.execution.place_bracket_order(
            quantity=quantity,
            entry_price=entry_price,
            take_profit_price=tp_price,
            stop_loss_price=sl_price,
            use_market_entry=use_market,
        )

        if not bracket:
            self.logger.error("bracket_order_failed")
            return

        # Wait for fill
        filled = await self.execution.wait_for_fill(timeout=30)

        if filled:
            fill_price = self.execution.get_fill_price()
            self.risk_manager.start_trade(fill_price, quantity)
            self.strategy.mark_traded()

            self.logger.info(
                "trade_entered",
                fill_price=round(fill_price, 2),
                quantity=quantity,
            )

            # Monitor position
            asyncio.create_task(self._monitor_position())
        else:
            self.logger.warning("entry_order_not_filled_cancelling")
            await self.execution.cancel_bracket_order()

    async def _monitor_position(self) -> None:
        """Monitor open position for exit."""
        if not self.execution:
            return

        self.logger.info("monitoring_position")

        exit_reason = await self.execution.wait_for_exit()

        if exit_reason:
            exit_price = self.execution.current_bracket.exit_price if self.execution.current_bracket else 0
            self.risk_manager.close_trade(exit_price, exit_reason)

            self.logger.info(
                "position_closed",
                exit_reason=exit_reason,
                exit_price=round(exit_price, 2),
            )

    async def _handle_flatten(self) -> None:
        """Handle force flatten near market close."""
        if not self.risk_manager or not self.risk_manager.has_open_position():
            return

        self.logger.warning("force_flatten_triggered")
        await self._flatten_position("FLATTEN_BEFORE_CLOSE")

    async def _flatten_position(self, reason: str) -> None:
        """Flatten position and close trade."""
        if not self.execution or not self.risk_manager:
            return

        exit_price = await self.execution.flatten_position()
        if exit_price > 0:
            self.risk_manager.close_trade(exit_price, reason)

    def _on_bar(self, bar: Bar) -> None:
        """Handle new bar from market data."""
        if self.strategy:
            self.strategy.add_bar(bar)

    def _on_quote(self, quote: Quote) -> None:
        """Handle quote update."""
        pass  # Quote is accessed directly from client


def parse_args() -> argparse.Namespace:
    """Parse command line arguments."""
    parser = argparse.ArgumentParser(
        description="AAPL Intraday Trading Bot for Interactive Brokers",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--paper",
        action="store_true",
        default=True,
        help="Run in paper trading mode (default)",
    )
    mode_group.add_argument(
        "--live",
        action="store_true",
        help="Run in live trading mode (REAL MONEY - requires confirmation)",
    )

    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Run without placing actual orders (for testing)",
    )

    parser.add_argument(
        "--env-file",
        type=str,
        default=".env",
        help="Path to .env configuration file",
    )

    parser.add_argument(
        "--show-account",
        action="store_true",
        help="Show account info and exit",
    )

    return parser.parse_args()


async def show_account_info(settings: Settings) -> None:
    """Connect and display account information."""
    client = IBKRClient(settings)
    try:
        await client.connect()
        if client.account_info:
            print("\n=== Account Information ===")
            print(f"Account ID: {client.account_info.account_id}")
            print(f"Type: {'PAPER' if client.account_info.is_paper else 'LIVE'}")
            print(f"Net Liquidation: ${client.account_info.net_liquidation:,.2f}")
            print(f"Available Funds: ${client.account_info.available_funds:,.2f}")
            print(f"Buying Power: ${client.account_info.buying_power:,.2f}")
            print(f"Currency: {client.account_info.currency}")
            print("===========================\n")
    finally:
        await client.disconnect()


async def async_main() -> int:
    """Async main entry point."""
    args = parse_args()

    # Load environment variables
    env_file = Path(args.env_file)
    if env_file.exists():
        load_dotenv(env_file)
    else:
        # Try config/.env.example for demo
        example_env = Path("config/.env.example")
        if example_env.exists():
            load_dotenv(example_env)

    # Override paper mode if --live specified
    if args.live:
        os.environ["IB_PAPER"] = "false"
        # Safety confirmation for live trading
        print("\n" + "=" * 60)
        print("WARNING: LIVE TRADING MODE SELECTED")
        print("This will use REAL MONEY. Proceed with caution!")
        print("=" * 60)
        confirm = input("\nType 'YES LIVE' to confirm: ")
        if confirm != "YES LIVE":
            print("Live trading cancelled.")
            return 1
    else:
        os.environ["IB_PAPER"] = "true"

    # Load settings
    settings = load_settings()

    # Setup logging
    logger = setup_logging()

    # Show account info and exit if requested
    if args.show_account:
        await show_account_info(settings)
        return 0

    # Create and run bot
    bot = TradingBot(settings, dry_run=args.dry_run)

    # Setup signal handlers
    loop = asyncio.get_event_loop()

    def signal_handler():
        logger.info("received_shutdown_signal")
        asyncio.create_task(bot.shutdown())

    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, signal_handler)

    # Startup
    if not await bot.startup():
        logger.error("startup_failed")
        return 1

    try:
        await bot.run()
    except Exception as e:
        logger.error("bot_error", error=str(e))
        return 1
    finally:
        await bot.shutdown()

    # Print final metrics
    if bot.risk_manager:
        metrics = bot.risk_manager.get_metrics()
        logger.info("final_metrics", **metrics)

    return 0


def main() -> int:
    """Main entry point."""
    return asyncio.run(async_main())


if __name__ == "__main__":
    sys.exit(main())
