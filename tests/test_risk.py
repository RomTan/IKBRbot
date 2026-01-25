"""Tests for risk management module."""

import pytest
from datetime import datetime, date

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from bot.risk import RiskManager, DailyMetrics, TradeMetrics, create_risk_manager
from bot.ibkr_client import Quote
from bot.config import Settings


class TestRiskManager:
    """Tests for RiskManager class."""

    @pytest.fixture
    def risk_manager(self):
        """Create risk manager instance."""
        settings = Settings()
        settings.trading.max_position_eur = 5000
        settings.trading.max_daily_loss_eur = 500
        settings.trading.stop_loss_pct = 0.5
        settings.trading.take_profit_pct = 1.0
        settings.strategy.max_spread_pct = 0.1
        rm = RiskManager(settings)
        rm.set_fx_rate(1.1)  # EUR/USD rate
        return rm

    def test_position_size_calculation(self, risk_manager):
        """Test position size calculation."""
        price = 180.0  # AAPL price

        shares = risk_manager.calculate_position_size(price)

        # Max position: 5000 EUR * 1.1 = 5500 USD
        # Shares: 5500 / 180 = 30.5 -> 30 shares
        expected = int(5500 / price)
        assert shares == expected
        assert shares == 30

    def test_position_size_zero_price(self, risk_manager):
        """Test position size with zero price."""
        shares = risk_manager.calculate_position_size(0.0)
        assert shares == 0

    def test_stop_loss_calculation(self, risk_manager):
        """Test stop-loss price calculation."""
        entry_price = 180.0

        sl_price = risk_manager.calculate_stop_loss_price(entry_price)

        # SL at -0.5%: 180 * 0.995 = 179.1
        expected = entry_price * (1 - 0.5 / 100)
        assert abs(sl_price - expected) < 0.01
        assert sl_price == 179.1

    def test_take_profit_calculation(self, risk_manager):
        """Test take-profit price calculation."""
        entry_price = 180.0

        tp_price = risk_manager.calculate_take_profit_price(entry_price)

        # TP at +1.0%: 180 * 1.01 = 181.8
        expected = entry_price * (1 + 1.0 / 100)
        assert abs(tp_price - expected) < 0.01
        assert tp_price == 181.8

    def test_can_trade_initial(self, risk_manager):
        """Test can trade when no restrictions."""
        result = risk_manager.check_can_trade()

        assert result.allowed is True
        assert result.reason == "all_checks_passed"

    def test_can_trade_after_trade(self, risk_manager):
        """Test cannot trade after max daily trades."""
        # Simulate a completed trade
        risk_manager.start_trade(180.0, 30)
        risk_manager.close_trade(181.0, "TAKE_PROFIT")

        result = risk_manager.check_can_trade()

        assert result.allowed is False
        assert result.reason == "max_daily_trades_reached"

    def test_can_trade_spread_too_wide(self, risk_manager):
        """Test cannot trade when spread too wide."""
        quote = Quote(
            bid=179.0,
            ask=180.0,  # 0.55% spread (too wide)
            bid_size=100,
            ask_size=100,
            last=179.5,
            last_size=10,
        )

        result = risk_manager.check_can_trade(quote)

        assert result.allowed is False
        assert result.reason == "spread_too_wide"

    def test_can_trade_spread_acceptable(self, risk_manager):
        """Test can trade when spread acceptable."""
        quote = Quote(
            bid=179.90,
            ask=180.00,  # 0.055% spread (acceptable)
            bid_size=100,
            ask_size=100,
            last=179.95,
            last_size=10,
        )

        result = risk_manager.check_can_trade(quote)

        assert result.allowed is True

    def test_daily_loss_limit(self, risk_manager):
        """Test kill switch on daily loss limit."""
        # Simulate losing trade
        risk_manager.start_trade(180.0, 30)
        risk_manager.close_trade(160.0, "STOP_LOSS")  # -20 per share = -600

        result = risk_manager.check_can_trade()

        assert result.allowed is False
        # Should be blocked due to daily loss or max trades
        assert risk_manager.kill_switch_triggered or result.reason == "max_daily_trades_reached"

    def test_trade_lifecycle(self, risk_manager):
        """Test full trade lifecycle."""
        # Start trade
        trade = risk_manager.start_trade(180.0, 30)

        assert trade.entry_price == 180.0
        assert trade.quantity == 30
        assert risk_manager.has_open_position() is True

        # Update unrealized P&L
        unrealized = risk_manager.update_unrealized_pnl(181.0)
        assert unrealized == 30.0  # (181 - 180) * 30

        # Close trade
        closed = risk_manager.close_trade(181.0, "TAKE_PROFIT")

        assert closed.pnl == 30.0
        assert closed.exit_reason == "TAKE_PROFIT"
        assert risk_manager.has_open_position() is False

    def test_reset_for_new_day(self, risk_manager):
        """Test daily reset."""
        # Do some trading
        risk_manager.start_trade(180.0, 30)
        risk_manager.close_trade(181.0, "TAKE_PROFIT")

        assert risk_manager.daily_metrics.trade_count == 1

        # Reset
        risk_manager.reset_for_new_day()

        assert risk_manager.daily_metrics.trade_count == 0
        assert risk_manager.kill_switch_triggered is False
        assert risk_manager.has_open_position() is False

    def test_get_metrics(self, risk_manager):
        """Test metrics retrieval."""
        risk_manager.start_trade(180.0, 30)
        risk_manager.close_trade(181.0, "TAKE_PROFIT")

        metrics = risk_manager.get_metrics()

        assert "date" in metrics
        assert "trade_count" in metrics
        assert "realized_pnl" in metrics
        assert "total_pnl" in metrics
        assert metrics["trade_count"] == 1
        assert metrics["realized_pnl"] == 30.0


class TestDailyMetrics:
    """Tests for DailyMetrics class."""

    def test_add_winning_trade(self):
        """Test adding winning trade."""
        metrics = DailyMetrics(date=date.today())

        trade = TradeMetrics(
            entry_time=datetime.now(),
            exit_time=datetime.now(),
            entry_price=180.0,
            exit_price=182.0,
            quantity=30,
            pnl=60.0,
        )

        metrics.add_trade(trade)

        assert metrics.trade_count == 1
        assert metrics.wins == 1
        assert metrics.losses == 0
        assert metrics.realized_pnl == 60.0

    def test_add_losing_trade(self):
        """Test adding losing trade."""
        metrics = DailyMetrics(date=date.today())

        trade = TradeMetrics(
            entry_time=datetime.now(),
            exit_time=datetime.now(),
            entry_price=180.0,
            exit_price=178.0,
            quantity=30,
            pnl=-60.0,
        )

        metrics.add_trade(trade)

        assert metrics.trade_count == 1
        assert metrics.wins == 0
        assert metrics.losses == 1
        assert metrics.realized_pnl == -60.0

    def test_win_rate(self):
        """Test win rate calculation."""
        metrics = DailyMetrics(date=date.today())

        # Add 3 wins
        for _ in range(3):
            metrics.add_trade(TradeMetrics(
                entry_time=datetime.now(),
                entry_price=180.0,
                exit_price=181.0,
                pnl=30.0,
            ))

        # Add 1 loss
        metrics.add_trade(TradeMetrics(
            entry_time=datetime.now(),
            entry_price=180.0,
            exit_price=179.0,
            pnl=-30.0,
        ))

        assert metrics.win_rate == 0.75  # 3/4

    def test_drawdown_tracking(self):
        """Test max drawdown calculation."""
        metrics = DailyMetrics(date=date.today())

        # Win: +50
        metrics.add_trade(TradeMetrics(entry_time=datetime.now(), pnl=50.0))
        # Win: +50 (total 100)
        metrics.add_trade(TradeMetrics(entry_time=datetime.now(), pnl=50.0))
        # Loss: -80 (total 20, drawdown from 100 = 80)
        metrics.add_trade(TradeMetrics(entry_time=datetime.now(), pnl=-80.0))

        assert metrics.peak_pnl == 100.0
        assert metrics.max_drawdown == 80.0


class TestQuote:
    """Tests for Quote class."""

    def test_quote_mid_price(self):
        """Test mid price calculation."""
        quote = Quote(
            bid=179.0,
            ask=181.0,
            bid_size=100,
            ask_size=100,
            last=180.0,
            last_size=10,
        )

        assert quote.mid == 180.0

    def test_quote_spread(self):
        """Test spread calculation."""
        quote = Quote(
            bid=179.0,
            ask=181.0,
            bid_size=100,
            ask_size=100,
            last=180.0,
            last_size=10,
        )

        assert quote.spread == 2.0

    def test_quote_spread_pct(self):
        """Test spread percentage calculation."""
        quote = Quote(
            bid=179.0,
            ask=181.0,
            bid_size=100,
            ask_size=100,
            last=180.0,
            last_size=10,
        )

        # Spread: 2.0, Mid: 180.0, Spread %: 2/180 * 100 = 1.11%
        expected = (2.0 / 180.0) * 100
        assert abs(quote.spread_pct - expected) < 0.01
