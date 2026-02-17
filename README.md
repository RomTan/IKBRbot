# AAPL Intraday Trading Bot for Interactive Brokers

A Python-based automated trading bot implementing a VWAP pullback strategy for AAPL (Apple Inc.) using Interactive Brokers API.

## Overview

This bot trades AAPL stock intraday using a VWAP (Volume Weighted Average Price) pullback strategy with the following characteristics:

- **Single Symbol**: AAPL only
- **Direction**: LONG only (no shorting)
- **Frequency**: Maximum 1 trade per day
- **Risk Management**: Bracket orders with stop-loss and take-profit
- **Safety**: Automatic position flattening before market close
- **Timezone**: Designed for Europe/Zurich, trading US market hours

## Strategy Logic

### Entry Conditions (LONG)
1. **Trend Filter**: Price must be above VWAP (bullish bias)
2. **Pullback**: Price pulls back close to VWAP (within tolerance)
3. **Confirmation**: Bullish candle (close > open) or break of previous high

### Exit Conditions
- **Take Profit**: Fixed percentage above entry (+1.0% default)
- **Stop Loss**: Fixed percentage below entry (-0.5% default)
- **Time Exit**: Forced flatten before US market close (never overnight)

## Project Structure

```
IKBRbot/
├── src/
│   └── bot/
│       ├── __init__.py
│       ├── main.py          # Entry point and bot orchestration
│       ├── config.py        # Configuration management
│       ├── logger.py        # Structured logging
│       ├── ibkr_client.py   # IBKR connection and market data
│       ├── strategy.py      # VWAP calculation and signals
│       ├── risk.py          # Position sizing and loss limits
│       ├── execution.py     # Bracket orders and order tracking
│       └── scheduler.py     # Trading window management
├── tests/
│   ├── test_strategy.py     # Strategy unit tests
│   └── test_risk.py         # Risk management tests
├── scripts/
│   ├── run_paper.sh         # Run in paper mode
│   ├── run_live.sh          # Run in live mode (with safety checks)
│   └── backtest.py          # Backtest on historical data
├── config/
│   └── .env.example         # Example configuration
├── data/                    # Historical data for backtest
├── logs/                    # Trading logs
├── pyproject.toml           # Project dependencies
├── Makefile                 # Common commands
└── README.md
```

## Prerequisites

### 1. Interactive Brokers Account
- IBKR Pro account (not IBKR Lite - API access required)
- Paper trading account for testing (recommended)

### 2. TWS or IB Gateway
Download and install one of:
- [Trader Workstation (TWS)](https://www.interactivebrokers.com/en/trading/tws.php)
- [IB Gateway](https://www.interactivebrokers.com/en/trading/ibgateway-stable.php) (lighter, recommended for bots)

### 3. API Configuration in TWS/Gateway
1. Open TWS or IB Gateway
2. Go to: **File > Global Configuration > API > Settings**
3. Enable: **Enable ActiveX and Socket Clients**
4. Set **Socket port**:
   - Paper: 7497 (TWS) or 4002 (Gateway)
   - Live: 7496 (TWS) or 4001 (Gateway)
5. **Trusted IPs**: Add `127.0.0.1`
6. Disable: **Read-Only API** (to allow order placement)

### 4. Market Data Subscriptions
For real-time AAPL data, you need market data subscriptions:
- **Minimum**: NASDAQ (Network C) - ~$1.50/month
- **Recommended**: NASDAQ TotalView (Level 2) - ~$14/month

Check your subscriptions: [IBKR Market Data](https://www.interactivebrokers.com/en/pricing/research-news-marketdata.php)

### 5. Python Environment
- Python 3.11 or higher
- pip or uv for package management

## Installation

### 1. Clone the Repository
```bash
git clone <repository-url>
cd IKBRbot
```

### 2. Create Virtual Environment
```bash
python3 -m venv .venv
source .venv/bin/activate  # Linux/macOS
# or
.venv\Scripts\activate     # Windows
```

### 3. Install Dependencies
```bash
# Production only
pip install -e .

# With development tools
pip install -e ".[dev,backtest]"
```

Or use the Makefile:
```bash
make install      # Production
make dev-install  # Development
```

### 4. Configure Environment
```bash
cp config/.env.example .env
```

Edit `.env` with your settings:
```env
# IBKR Connection
IB_HOST=127.0.0.1
IB_PORT=7497              # 7497=TWS Paper, 4002=Gateway Paper
IB_CLIENT_ID=1
IB_ACCOUNT=DU1234567      # Your paper account ID
IB_PAPER=true             # MUST be true for paper trading

# Trading Parameters
MAX_POSITION_EUR=5000     # Max position size
MAX_DAILY_LOSS_EUR=500    # Daily loss limit (kill switch)
STOP_LOSS_PCT=0.5         # Stop-loss percentage
TAKE_PROFIT_PCT=1.0       # Take-profit percentage

# Schedule (Europe/Zurich)
TRADING_START=15:35       # After US market open
TRADING_END=21:55         # Before US market close
TIMEZONE=Europe/Zurich
```

## Usage

### Verify Connection
Before running the bot, verify your IBKR connection:
```bash
make show-account
```

This will display your account information and confirm paper/live status.

### Run in Paper Mode (Recommended)
```bash
make run-paper
# or
./scripts/run_paper.sh
# or
python -m bot.main --paper
```

### Run with Dry-Run (No Orders)
Test the signal logic without placing actual orders:
```bash
make dry-run
# or
python -m bot.main --paper --dry-run
```

### Run in Live Mode
**WARNING: This uses real money!**

```bash
make run-live
# or
./scripts/run_live.sh
```

The live script requires explicit confirmation and safety acknowledgment.

### Run Backtest
Test the strategy on historical data:
```bash
# Generate sample data and run backtest
make backtest

# Or with custom data
make backtest-custom DATA=path/to/aapl_data.csv SL=0.5 TP=1.0
```

### View Logs
```bash
make logs
# or
tail -f logs/trading_bot.log
```

## Configuration Reference

### Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `IB_HOST` | 127.0.0.1 | TWS/Gateway host |
| `IB_PORT` | 7497 | API port |
| `IB_CLIENT_ID` | 1 | Client ID (unique per connection) |
| `IB_ACCOUNT` | | Your IBKR account ID |
| `IB_PAPER` | true | Paper trading mode |
| `IB_TIMEOUT` | 30 | Connection timeout (seconds) |
| `MAX_POSITION_EUR` | 5000 | Max position size in EUR |
| `MAX_DAILY_LOSS_EUR` | 500 | Kill switch threshold |
| `STOP_LOSS_PCT` | 0.5 | Stop-loss percentage |
| `TAKE_PROFIT_PCT` | 1.0 | Take-profit percentage |
| `ENTRY_ORDER_TYPE` | LIMIT | Order type (LIMIT or MARKET) |
| `VWAP_PULLBACK_TOLERANCE` | 0.002 | Pullback tolerance (0.2%) |
| `MAX_SPREAD_PCT` | 0.1 | Max spread to allow entry |
| `TRADING_START` | 15:35 | Trading window start (local TZ) |
| `TRADING_END` | 21:55 | Trading window end |
| `TIMEZONE` | Europe/Zurich | Local timezone |
| `LOG_LEVEL` | INFO | Logging level |

### Port Reference

| Mode | TWS Port | Gateway Port |
|------|----------|--------------|
| Paper | 7497 | 4002 |
| Live | 7496 | 4001 |

## Testing

Run the test suite:
```bash
make test           # Run tests
make test-cov       # Run with coverage report
```

## Go-Live Checklist

Before switching to live trading:

- [ ] **Paper Trading**: Run for at least 2-4 weeks in paper mode
- [ ] **Review Trades**: Analyze paper trading results
- [ ] **Verify Settings**: Double-check all configuration
- [ ] **Account Setup**: Ensure live account has sufficient funds
- [ ] **Market Data**: Verify live market data subscriptions
- [ ] **Port Change**: Update `IB_PORT` to live port (7496/4001)
- [ ] **Paper Flag**: Set `IB_PAPER=false`
- [ ] **Risk Limits**: Review and possibly reduce initial position size
- [ ] **Monitoring**: Have a plan to monitor the bot
- [ ] **Manual Override**: Know how to manually close positions in TWS

## Safety & Compliance

### Risk Warnings

1. **No Guarantee of Profits**: This bot is for educational purposes. Past performance does not guarantee future results.

2. **Loss of Capital**: Automated trading can result in significant financial losses. Never trade with money you cannot afford to lose.

3. **Technical Failures**: Network issues, API errors, or bugs can cause unexpected behavior. Always monitor your positions.

4. **Market Risk**: Intraday trading is inherently risky. Markets can move against you rapidly.

### Safety Features

- **Paper Mode Default**: Bot starts in paper mode by default
- **Kill Switch**: Automatic shutdown on daily loss limit
- **Spread Guard**: Won't enter if spread is too wide
- **Force Flatten**: Automatic position closure before market close
- **One Trade Limit**: Maximum one trade per day
- **Account Verification**: Confirms paper/live account on startup

### Best Practices

1. **Start Small**: Begin with minimal position size
2. **Paper First**: Always test in paper mode first
3. **Monitor**: Don't leave the bot completely unattended initially
4. **Logs**: Review logs daily for any issues
5. **Backup**: Know how to manually manage positions in TWS

### Regulatory Notes

- This is educational software, not financial advice
- You are responsible for compliance with your jurisdiction's regulations
- IBKR may have specific rules for automated trading
- Consider consulting a financial advisor before live trading

## Troubleshooting

### Connection Issues

**"Connection refused"**
- Ensure TWS/Gateway is running
- Check the API is enabled in settings
- Verify the port number matches

**"Not connected"**
- Check if another client is using the same client ID
- Restart TWS/Gateway

### Market Data Issues

**"No market data"**
- Verify market data subscriptions
- Check if market is open
- Ensure you're requesting data for the correct exchange

### Order Issues

**"Order rejected"**
- Check account has sufficient buying power
- Verify you're not violating PDT rules
- Check order price is within valid range

## License

MIT License - See LICENSE file for details.

## Disclaimer

This software is provided "as is" without warranty of any kind. The authors are not responsible for any financial losses incurred through the use of this software. Trading involves substantial risk of loss and is not suitable for all investors.

---

**Remember: Always start with paper trading and thoroughly test before using real money.**
