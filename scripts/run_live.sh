#!/bin/bash
# =============================================================================
# Run AAPL Trading Bot in LIVE mode
# =============================================================================
# WARNING: This script runs the bot with REAL MONEY!
# Only use after thorough paper trading validation.
#
# Prerequisites:
#   - TWS or IB Gateway running on port 7496 (live) or 4001 (gateway live)
#   - .env file configured with your live trading account
#   - Market data subscriptions active (NASDAQ TotalView recommended)
#   - Virtual environment activated
#
# Usage: ./scripts/run_live.sh
# =============================================================================

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(dirname "$SCRIPT_DIR")"

cd "$PROJECT_DIR"

# Check for .env file
if [ ! -f ".env" ]; then
    echo "Error: .env file not found."
    echo "Copy config/.env.example to .env and configure your settings."
    exit 1
fi

echo ""
echo "!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!"
echo "!                                      !"
echo "!     WARNING: LIVE TRADING MODE       !"
echo "!                                      !"
echo "!   This will trade with REAL MONEY!   !"
echo "!                                      !"
echo "!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!"
echo ""

# Pre-flight checklist
echo "Pre-flight checklist:"
echo "====================="
echo "[ ] TWS/Gateway running on LIVE port (7496/4001)"
echo "[ ] .env configured for live account"
echo "[ ] Market data subscriptions active"
echo "[ ] Sufficient paper trading history"
echo "[ ] Risk parameters reviewed"
echo "[ ] Funds available in account"
echo ""

# Require explicit confirmation
read -p "Have you completed the pre-flight checklist? (yes/no): " confirm1
if [ "$confirm1" != "yes" ]; then
    echo "Please complete the checklist before running live."
    exit 1
fi

read -p "Type 'I ACCEPT THE RISKS' to continue: " confirm2
if [ "$confirm2" != "I ACCEPT THE RISKS" ]; then
    echo "Confirmation not received. Exiting."
    exit 1
fi

echo ""
echo "========================================"
echo "AAPL Trading Bot - LIVE MODE"
echo "========================================"
echo "Starting bot in LIVE trading mode..."
echo "Press Ctrl+C to stop."
echo ""

# Run the bot in live mode
PYTHONPATH="$PROJECT_DIR/src" python -m bot.main --live
