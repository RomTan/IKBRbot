#!/bin/bash
# =============================================================================
# Run AAPL Trading Bot in PAPER mode
# =============================================================================
# This script runs the bot in paper trading mode (default safe mode).
# Make sure TWS/IB Gateway is running with paper trading enabled.
#
# Prerequisites:
#   - TWS or IB Gateway running on port 7497 (paper) or 4002 (gateway paper)
#   - .env file configured with your paper trading account
#   - Virtual environment activated
#
# Usage: ./scripts/run_paper.sh [--dry-run]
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

# Check for virtual environment
if [ -z "$VIRTUAL_ENV" ]; then
    echo "Warning: No virtual environment detected."
    echo "Consider running: source .venv/bin/activate"
fi

echo "========================================"
echo "AAPL Trading Bot - PAPER MODE"
echo "========================================"
echo "Starting bot in PAPER trading mode..."
echo "Press Ctrl+C to stop."
echo ""

# Run the bot
PYTHONPATH="$PROJECT_DIR/src" python -m bot.main --paper "$@"
