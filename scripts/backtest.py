#!/usr/bin/env python3
"""
Backtest script for AAPL VWAP pullback strategy.

Reads historical 1-minute bars from CSV and simulates the trading strategy.

Usage:
    python scripts/backtest.py --data data/aapl_1min.csv [--start 2024-01-01] [--end 2024-12-31]

CSV format expected:
    timestamp,open,high,low,close,volume
    2024-01-02 09:30:00,185.50,185.75,185.25,185.60,100000
"""

import argparse
import sys
from dataclasses import dataclass, field
from datetime import datetime, date, time, timedelta
from pathlib import Path
from typing import Optional

import pandas as pd
import numpy as np

# Add src to path
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from bot.strategy import VWAPStrategy, SignalType, Bar
from bot.config import Settings


@dataclass
class BacktestTrade:
    """Record of a backtest trade."""

    entry_date: date
    entry_time: datetime
    entry_price: float
    exit_time: datetime | None = None
    exit_price: float = 0.0
    exit_reason: str = ""
    quantity: int = 0
    pnl: float = 0.0
    pnl_pct: float = 0.0


@dataclass
class BacktestResult:
    """Results of backtest run."""

    start_date: date
    end_date: date
    total_trades: int = 0
    winning_trades: int = 0
    losing_trades: int = 0
    total_pnl: float = 0.0
    max_drawdown: float = 0.0
    win_rate: float = 0.0
    avg_win: float = 0.0
    avg_loss: float = 0.0
    profit_factor: float = 0.0
    trades: list[BacktestTrade] = field(default_factory=list)

    def calculate_stats(self) -> None:
        """Calculate statistics from trades."""
        if not self.trades:
            return

        self.total_trades = len(self.trades)
        wins = [t for t in self.trades if t.pnl > 0]
        losses = [t for t in self.trades if t.pnl < 0]

        self.winning_trades = len(wins)
        self.losing_trades = len(losses)
        self.total_pnl = sum(t.pnl for t in self.trades)
        self.win_rate = self.winning_trades / self.total_trades if self.total_trades > 0 else 0

        if wins:
            self.avg_win = sum(t.pnl for t in wins) / len(wins)
        if losses:
            self.avg_loss = sum(t.pnl for t in losses) / len(losses)

        total_wins = sum(t.pnl for t in wins)
        total_losses = abs(sum(t.pnl for t in losses))
        self.profit_factor = total_wins / total_losses if total_losses > 0 else float("inf")

        # Calculate drawdown
        equity_curve = []
        cumulative = 0
        for trade in self.trades:
            cumulative += trade.pnl
            equity_curve.append(cumulative)

        if equity_curve:
            peak = equity_curve[0]
            max_dd = 0
            for equity in equity_curve:
                if equity > peak:
                    peak = equity
                dd = peak - equity
                if dd > max_dd:
                    max_dd = dd
            self.max_drawdown = max_dd


class Backtester:
    """
    Backtest engine for VWAP pullback strategy.

    Simulates:
    - Signal generation based on VWAP
    - Entry via limit/market order
    - Exit via take-profit or stop-loss
    - One trade per day limit
    - Force flatten before close
    """

    def __init__(
        self,
        stop_loss_pct: float = 0.5,
        take_profit_pct: float = 1.0,
        max_position_usd: float = 5500,  # ~5000 EUR
        vwap_pullback_tolerance: float = 0.002,
        min_bars_above_vwap: int = 3,
    ):
        """Initialize backtester."""
        self.stop_loss_pct = stop_loss_pct
        self.take_profit_pct = take_profit_pct
        self.max_position_usd = max_position_usd
        self.vwap_pullback_tolerance = vwap_pullback_tolerance
        self.min_bars_above_vwap = min_bars_above_vwap

        # Trading hours (US Eastern)
        self.market_open = time(9, 30)
        self.market_close = time(16, 0)
        self.flatten_time = time(15, 55)

        self.strategy: VWAPStrategy | None = None
        self.result: BacktestResult | None = None

    def load_data(self, csv_path: str) -> pd.DataFrame:
        """Load CSV data into DataFrame."""
        df = pd.read_csv(csv_path, parse_dates=["timestamp"])
        df = df.sort_values("timestamp")
        df = df.reset_index(drop=True)

        # Ensure columns exist
        required = ["timestamp", "open", "high", "low", "close", "volume"]
        for col in required:
            if col not in df.columns:
                raise ValueError(f"Missing required column: {col}")

        return df

    def run(
        self,
        data: pd.DataFrame,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> BacktestResult:
        """
        Run backtest on historical data.

        Args:
            data: DataFrame with OHLCV data
            start_date: Optional start date filter
            end_date: Optional end date filter

        Returns:
            BacktestResult with all trades and statistics
        """
        # Filter date range
        if start_date:
            data = data[data["timestamp"].dt.date >= start_date]
        if end_date:
            data = data[data["timestamp"].dt.date <= end_date]

        if data.empty:
            raise ValueError("No data after date filtering")

        # Initialize strategy with custom settings
        settings = Settings()
        settings.strategy.vwap_pullback_tolerance = self.vwap_pullback_tolerance
        settings.strategy.min_bars_above_vwap = self.min_bars_above_vwap
        settings.trading.stop_loss_pct = self.stop_loss_pct
        settings.trading.take_profit_pct = self.take_profit_pct

        self.strategy = VWAPStrategy(settings)

        # Initialize result
        self.result = BacktestResult(
            start_date=data["timestamp"].dt.date.min(),
            end_date=data["timestamp"].dt.date.max(),
        )

        # Group by date
        grouped = data.groupby(data["timestamp"].dt.date)

        for trade_date, day_data in grouped:
            self._process_day(trade_date, day_data)

        # Calculate final statistics
        self.result.calculate_stats()
        return self.result

    def _process_day(self, trade_date: date, data: pd.DataFrame) -> None:
        """Process a single trading day."""
        # Reset strategy for new day
        self.strategy.reset_for_new_day(datetime.combine(trade_date, self.market_open))

        # Filter to regular trading hours
        data = data[
            (data["timestamp"].dt.time >= self.market_open)
            & (data["timestamp"].dt.time < self.market_close)
        ]

        if data.empty:
            return

        current_trade: BacktestTrade | None = None
        stop_price = 0.0
        take_profit_price = 0.0

        for _, row in data.iterrows():
            # Create bar
            bar = Bar(
                time=row["timestamp"],
                open=row["open"],
                high=row["high"],
                low=row["low"],
                close=row["close"],
                volume=int(row["volume"]),
            )

            # Check for exit first if in trade
            if current_trade:
                # Check stop loss (using low price)
                if bar.low <= stop_price:
                    current_trade.exit_time = bar.time
                    current_trade.exit_price = stop_price  # Assume fill at stop
                    current_trade.exit_reason = "STOP_LOSS"
                    self._close_trade(current_trade)
                    current_trade = None
                    continue

                # Check take profit (using high price)
                if bar.high >= take_profit_price:
                    current_trade.exit_time = bar.time
                    current_trade.exit_price = take_profit_price  # Assume fill at TP
                    current_trade.exit_reason = "TAKE_PROFIT"
                    self._close_trade(current_trade)
                    current_trade = None
                    continue

                # Check flatten time
                if bar.time.time() >= self.flatten_time:
                    current_trade.exit_time = bar.time
                    current_trade.exit_price = bar.close
                    current_trade.exit_reason = "FLATTEN"
                    self._close_trade(current_trade)
                    current_trade = None
                    continue

            # Add bar to strategy
            self.strategy.add_bar(bar)

            # Check for entry signal (if not in trade and not past flatten time)
            if current_trade is None and bar.time.time() < self.flatten_time:
                signal = self.strategy.get_signal()

                if signal.is_valid and signal.type == SignalType.LONG:
                    # Calculate position size
                    quantity = int(self.max_position_usd / bar.close)
                    if quantity <= 0:
                        continue

                    # Enter trade
                    entry_price = bar.close  # Assume fill at close
                    stop_price = entry_price * (1 - self.stop_loss_pct / 100)
                    take_profit_price = entry_price * (1 + self.take_profit_pct / 100)

                    current_trade = BacktestTrade(
                        entry_date=trade_date,
                        entry_time=bar.time,
                        entry_price=entry_price,
                        quantity=quantity,
                    )

                    self.strategy.mark_traded()

        # End of day - flatten if still in trade
        if current_trade:
            last_bar = data.iloc[-1]
            current_trade.exit_time = last_bar["timestamp"]
            current_trade.exit_price = last_bar["close"]
            current_trade.exit_reason = "EOD_FLATTEN"
            self._close_trade(current_trade)

    def _close_trade(self, trade: BacktestTrade) -> None:
        """Close trade and record results."""
        trade.pnl = (trade.exit_price - trade.entry_price) * trade.quantity
        trade.pnl_pct = ((trade.exit_price - trade.entry_price) / trade.entry_price) * 100
        self.result.trades.append(trade)


def print_results(result: BacktestResult) -> None:
    """Print backtest results."""
    print("\n" + "=" * 60)
    print("BACKTEST RESULTS")
    print("=" * 60)
    print(f"Period: {result.start_date} to {result.end_date}")
    print("-" * 60)
    print(f"Total Trades:     {result.total_trades}")
    print(f"Winning Trades:   {result.winning_trades}")
    print(f"Losing Trades:    {result.losing_trades}")
    print(f"Win Rate:         {result.win_rate * 100:.1f}%")
    print("-" * 60)
    print(f"Total P&L:        ${result.total_pnl:,.2f}")
    print(f"Avg Win:          ${result.avg_win:,.2f}")
    print(f"Avg Loss:         ${result.avg_loss:,.2f}")
    print(f"Profit Factor:    {result.profit_factor:.2f}")
    print(f"Max Drawdown:     ${result.max_drawdown:,.2f}")
    print("=" * 60)

    # Print recent trades
    if result.trades:
        print("\nRecent Trades:")
        print("-" * 60)
        for trade in result.trades[-10:]:
            print(
                f"{trade.entry_date} | Entry: ${trade.entry_price:.2f} | "
                f"Exit: ${trade.exit_price:.2f} | {trade.exit_reason:12} | "
                f"P&L: ${trade.pnl:>8.2f}"
            )
        print("-" * 60)


def generate_sample_data(output_path: str, days: int = 30) -> None:
    """Generate sample AAPL data for testing."""
    print(f"Generating {days} days of sample data...")

    np.random.seed(42)
    data = []
    base_price = 180.0

    start_date = datetime.now() - timedelta(days=days)

    for day_offset in range(days):
        current_date = start_date + timedelta(days=day_offset)

        # Skip weekends
        if current_date.weekday() >= 5:
            continue

        # Generate intraday bars (9:30 - 16:00)
        for minute in range(390):  # 6.5 hours * 60 minutes
            timestamp = current_date.replace(
                hour=9, minute=30, second=0, microsecond=0
            ) + timedelta(minutes=minute)

            # Random walk with slight upward bias
            change = np.random.normal(0.001, 0.05)
            base_price *= (1 + change / 100)

            # Generate OHLC
            open_price = base_price
            close_price = base_price * (1 + np.random.normal(0, 0.01) / 100)
            high_price = max(open_price, close_price) * (1 + abs(np.random.normal(0, 0.02)) / 100)
            low_price = min(open_price, close_price) * (1 - abs(np.random.normal(0, 0.02)) / 100)
            volume = int(np.random.uniform(50000, 500000))

            data.append({
                "timestamp": timestamp,
                "open": round(open_price, 2),
                "high": round(high_price, 2),
                "low": round(low_price, 2),
                "close": round(close_price, 2),
                "volume": volume,
            })

    df = pd.DataFrame(data)
    df.to_csv(output_path, index=False)
    print(f"Sample data saved to {output_path}")


def main():
    """Main entry point."""
    parser = argparse.ArgumentParser(
        description="Backtest AAPL VWAP pullback strategy"
    )

    parser.add_argument(
        "--data",
        type=str,
        help="Path to CSV file with OHLCV data",
    )

    parser.add_argument(
        "--generate-sample",
        action="store_true",
        help="Generate sample data for testing",
    )

    parser.add_argument(
        "--start",
        type=str,
        help="Start date (YYYY-MM-DD)",
    )

    parser.add_argument(
        "--end",
        type=str,
        help="End date (YYYY-MM-DD)",
    )

    parser.add_argument(
        "--stop-loss",
        type=float,
        default=0.5,
        help="Stop loss percentage (default: 0.5)",
    )

    parser.add_argument(
        "--take-profit",
        type=float,
        default=1.0,
        help="Take profit percentage (default: 1.0)",
    )

    parser.add_argument(
        "--position-size",
        type=float,
        default=5500,
        help="Max position size in USD (default: 5500)",
    )

    parser.add_argument(
        "--output",
        type=str,
        help="Output CSV path for trades",
    )

    args = parser.parse_args()

    # Generate sample data if requested
    if args.generate_sample:
        output_path = args.data or "data/aapl_sample.csv"
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        generate_sample_data(output_path)
        if not args.data:
            return 0

    if not args.data:
        print("Error: --data required (or use --generate-sample)")
        return 1

    # Check file exists
    if not Path(args.data).exists():
        print(f"Error: File not found: {args.data}")
        return 1

    # Parse dates
    start_date = None
    end_date = None
    if args.start:
        start_date = datetime.strptime(args.start, "%Y-%m-%d").date()
    if args.end:
        end_date = datetime.strptime(args.end, "%Y-%m-%d").date()

    # Run backtest
    backtester = Backtester(
        stop_loss_pct=args.stop_loss,
        take_profit_pct=args.take_profit,
        max_position_usd=args.position_size,
    )

    print(f"Loading data from {args.data}...")
    data = backtester.load_data(args.data)
    print(f"Loaded {len(data)} bars")

    print("Running backtest...")
    result = backtester.run(data, start_date, end_date)

    # Print results
    print_results(result)

    # Save trades to CSV if requested
    if args.output and result.trades:
        trades_df = pd.DataFrame([
            {
                "entry_date": t.entry_date,
                "entry_time": t.entry_time,
                "entry_price": t.entry_price,
                "exit_time": t.exit_time,
                "exit_price": t.exit_price,
                "exit_reason": t.exit_reason,
                "quantity": t.quantity,
                "pnl": t.pnl,
                "pnl_pct": t.pnl_pct,
            }
            for t in result.trades
        ])
        trades_df.to_csv(args.output, index=False)
        print(f"\nTrades saved to {args.output}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
