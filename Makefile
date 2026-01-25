# =============================================================================
# AAPL Trading Bot - Makefile
# =============================================================================
# Common commands for development and running the bot.
#
# Usage: make <target>
# =============================================================================

.PHONY: help install dev-install lint format test test-cov run-paper run-live \
        backtest show-account clean logs

PYTHON ?= python3
PIP ?= pip
VENV ?= .venv
SRC_DIR = src
TEST_DIR = tests

# Default target
help:
	@echo "AAPL Trading Bot - Available commands:"
	@echo ""
	@echo "Setup:"
	@echo "  make install      - Install production dependencies"
	@echo "  make dev-install  - Install with development dependencies"
	@echo "  make venv         - Create virtual environment"
	@echo ""
	@echo "Development:"
	@echo "  make lint         - Run linter (ruff)"
	@echo "  make format       - Format code (ruff)"
	@echo "  make test         - Run tests"
	@echo "  make test-cov     - Run tests with coverage"
	@echo ""
	@echo "Running:"
	@echo "  make run-paper    - Run bot in PAPER mode (safe)"
	@echo "  make run-live     - Run bot in LIVE mode (real money!)"
	@echo "  make dry-run      - Run bot without placing orders"
	@echo "  make show-account - Show connected account info"
	@echo ""
	@echo "Backtest:"
	@echo "  make backtest     - Run backtest with sample data"
	@echo "  make gen-data     - Generate sample data for backtest"
	@echo ""
	@echo "Utilities:"
	@echo "  make logs         - Tail the log file"
	@echo "  make clean        - Clean generated files"
	@echo ""

# =============================================================================
# Setup
# =============================================================================

venv:
	$(PYTHON) -m venv $(VENV)
	@echo "Virtual environment created at $(VENV)"
	@echo "Activate with: source $(VENV)/bin/activate"

install:
	$(PIP) install -e .

dev-install:
	$(PIP) install -e ".[dev,backtest]"

# =============================================================================
# Development
# =============================================================================

lint:
	ruff check $(SRC_DIR) $(TEST_DIR)

format:
	ruff format $(SRC_DIR) $(TEST_DIR)
	ruff check --fix $(SRC_DIR) $(TEST_DIR)

test:
	PYTHONPATH=$(SRC_DIR) pytest $(TEST_DIR) -v

test-cov:
	PYTHONPATH=$(SRC_DIR) pytest $(TEST_DIR) -v --cov=$(SRC_DIR)/bot --cov-report=term-missing

# =============================================================================
# Running the Bot
# =============================================================================

run-paper:
	@if [ ! -f .env ]; then \
		echo "Error: .env file not found. Copy config/.env.example to .env"; \
		exit 1; \
	fi
	PYTHONPATH=$(SRC_DIR) $(PYTHON) -m bot.main --paper

run-live:
	@echo ""
	@echo "WARNING: This will run with REAL MONEY!"
	@echo "Use scripts/run_live.sh for proper safety checks."
	@echo ""
	./scripts/run_live.sh

dry-run:
	@if [ ! -f .env ]; then \
		echo "Error: .env file not found. Copy config/.env.example to .env"; \
		exit 1; \
	fi
	PYTHONPATH=$(SRC_DIR) $(PYTHON) -m bot.main --paper --dry-run

show-account:
	@if [ ! -f .env ]; then \
		echo "Error: .env file not found. Copy config/.env.example to .env"; \
		exit 1; \
	fi
	PYTHONPATH=$(SRC_DIR) $(PYTHON) -m bot.main --show-account

# =============================================================================
# Backtest
# =============================================================================

gen-data:
	@mkdir -p data
	PYTHONPATH=$(SRC_DIR) $(PYTHON) scripts/backtest.py --generate-sample --data data/aapl_sample.csv

backtest: gen-data
	PYTHONPATH=$(SRC_DIR) $(PYTHON) scripts/backtest.py \
		--data data/aapl_sample.csv \
		--stop-loss 0.5 \
		--take-profit 1.0 \
		--output data/backtest_trades.csv

backtest-custom:
	@if [ -z "$(DATA)" ]; then \
		echo "Usage: make backtest-custom DATA=path/to/data.csv"; \
		exit 1; \
	fi
	PYTHONPATH=$(SRC_DIR) $(PYTHON) scripts/backtest.py \
		--data $(DATA) \
		--stop-loss $(or $(SL),0.5) \
		--take-profit $(or $(TP),1.0)

# =============================================================================
# Utilities
# =============================================================================

logs:
	@mkdir -p logs
	@if [ -f logs/trading_bot.log ]; then \
		tail -f logs/trading_bot.log; \
	else \
		echo "No log file yet. Run the bot first."; \
	fi

clean:
	rm -rf $(VENV)
	rm -rf __pycache__ $(SRC_DIR)/**/__pycache__ $(TEST_DIR)/__pycache__
	rm -rf .pytest_cache .ruff_cache .mypy_cache
	rm -rf *.egg-info $(SRC_DIR)/*.egg-info
	rm -rf htmlcov .coverage
	rm -rf dist build
	@echo "Cleaned generated files"

# =============================================================================
# Docker (optional)
# =============================================================================

docker-build:
	docker build -t aapl-trading-bot .

docker-run:
	docker run --rm -it \
		-v $(PWD)/.env:/app/.env:ro \
		-v $(PWD)/logs:/app/logs \
		--network host \
		aapl-trading-bot
