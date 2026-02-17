# CLAUDE.md - AI Assistant Guide for IKBRbot

## Project Overview

**IKBRbot** is a trading bot designed for automated trading with Interactive Brokers (IBKR). The project aims to provide algorithmic trading capabilities leveraging the Interactive Brokers API.

**Status:** Early development phase - project structure and core implementation pending.

## Repository Structure

```
IKBRbot/
├── CLAUDE.md          # AI assistant guide (this file)
├── readme.md          # Project description
└── (future structure below)
```

### Recommended Future Structure

```
IKBRbot/
├── src/               # Source code
│   ├── api/           # IBKR API integration
│   ├── strategies/    # Trading strategies
│   ├── utils/         # Helper utilities
│   └── main.py        # Application entry point
├── tests/             # Test files
├── config/            # Configuration files
├── logs/              # Trading logs (gitignored)
├── docs/              # Additional documentation
├── requirements.txt   # Python dependencies
├── .env.example       # Environment template
└── .gitignore         # Git ignore rules
```

## Technology Stack (Recommended)

- **Language:** Python 3.10+
- **IBKR Integration:** `ib_insync` library (recommended) or TWS API
- **Data Handling:** pandas, numpy
- **Scheduling:** APScheduler or native scheduling
- **Configuration:** python-dotenv for environment variables
- **Testing:** pytest

## Development Guidelines

### Code Conventions

1. **Python Style:** Follow PEP 8 guidelines
2. **Type Hints:** Use type annotations for function parameters and returns
3. **Docstrings:** Use Google-style docstrings for all public functions/classes
4. **Naming:**
   - snake_case for functions and variables
   - PascalCase for classes
   - UPPER_CASE for constants

### Security Best Practices

**CRITICAL:** This is a financial trading application. Security is paramount.

1. **Never commit credentials:**
   - API keys, passwords, account numbers must be in `.env` files
   - Add `.env` to `.gitignore`
   - Use `.env.example` as a template without real values

2. **Validate all inputs:**
   - Sanitize any external data before processing
   - Validate order parameters before submission

3. **Risk Management:**
   - Implement position size limits
   - Add stop-loss mechanisms
   - Include circuit breakers for unusual market conditions

4. **Logging:**
   - Log all trading decisions and executions
   - Never log sensitive credentials
   - Maintain audit trails for compliance

### Error Handling

1. Handle API connection failures gracefully
2. Implement retry logic with exponential backoff for network issues
3. Log all errors with sufficient context for debugging
4. Fail safely - prefer no trade over wrong trade

## Interactive Brokers Integration

### Connection Modes

- **Paper Trading:** Use paper trading account for testing (port 7497)
- **Live Trading:** Production account (port 7496)
- **TWS vs Gateway:** IB Gateway is recommended for automated systems

### API Considerations

1. Respect rate limits (max 50 messages/second)
2. Handle market data subscriptions carefully
3. Implement proper connection/reconnection handling
4. Be aware of trading hours and market calendars

## Common Commands

```bash
# Install dependencies (when requirements.txt exists)
pip install -r requirements.txt

# Run tests
pytest tests/

# Start the bot (placeholder)
python src/main.py

# Start in paper trading mode
python src/main.py --paper
```

## Testing Strategy

1. **Unit Tests:** Test individual functions and utilities
2. **Integration Tests:** Test API interactions with paper account
3. **Backtesting:** Historical data validation of strategies
4. **Paper Trading:** Real-time testing without financial risk

## Git Workflow

### Branch Naming

- `main` - Production-ready code
- `develop` - Integration branch for features
- `feature/*` - New features
- `fix/*` - Bug fixes
- `claude/*` - AI-assisted development branches

### Commit Messages

Use conventional commits format:
```
type(scope): description

feat(strategy): add moving average crossover strategy
fix(api): handle connection timeout gracefully
docs(readme): update installation instructions
```

## AI Assistant Notes

### When Working on This Project

1. **Prioritize Safety:** Trading applications can cause financial loss. Always:
   - Double-check order logic
   - Ensure proper validation is in place
   - Default to paper trading mode for testing

2. **No Hardcoded Credentials:** Never include real API keys, account numbers, or passwords in code

3. **Conservative Changes:** Financial code should be modified carefully
   - Prefer small, focused changes
   - Ensure test coverage for trading logic

4. **Documentation:** Keep trading strategies and their parameters well-documented

5. **Logging:** Ensure all trading decisions are logged for auditing

### Key Files to Understand

When this project grows, key files to examine:
- `src/main.py` - Application entry point
- `src/api/` - IBKR connection and order management
- `src/strategies/` - Trading strategy implementations
- `config/` - Configuration and parameters
- `requirements.txt` - Dependencies

### Typical Tasks

1. **Adding a strategy:** Create new file in `src/strategies/`, inherit from base strategy class
2. **API changes:** Modify `src/api/` modules, ensure error handling
3. **Configuration:** Update config files and document parameters
4. **Testing:** Add tests in `tests/` directory with matching structure

## Resources

- [Interactive Brokers API Documentation](https://interactivebrokers.github.io/tws-api/)
- [ib_insync Library](https://ib-insync.readthedocs.io/)
- [TWS API Reference](https://interactivebrokers.com/en/index.php?f=5041)

## Project Contacts

- **Author:** Romain Tanzer
- **Repository:** IKBRbot

---

*Last updated: 2026-01-25*
