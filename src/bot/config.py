"""Configuration management using Pydantic settings."""

import os
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class IBKRSettings(BaseSettings):
    """Interactive Brokers connection settings."""

    model_config = SettingsConfigDict(env_prefix="IB_")

    host: str = Field(default="127.0.0.1", description="TWS/Gateway host")
    port: int = Field(default=7497, description="TWS/Gateway port")
    client_id: int = Field(default=1, description="Unique client ID")
    account: str = Field(default="", description="IBKR account ID")
    paper: bool = Field(default=True, description="Paper trading mode")
    timeout: int = Field(default=30, description="Connection timeout (seconds)")
    reconnect_attempts: int = Field(default=3, description="Reconnection attempts")

    @field_validator("port")
    @classmethod
    def validate_port(cls, v: int) -> int:
        """Validate port is in valid range."""
        if not 1 <= v <= 65535:
            raise ValueError(f"Port must be between 1 and 65535, got {v}")
        return v

    @property
    def is_paper_port(self) -> bool:
        """Check if port corresponds to paper trading."""
        return self.port in (7497, 4002)


class TradingSettings(BaseSettings):
    """Trading parameters."""

    model_config = SettingsConfigDict(env_prefix="")

    symbol: str = Field(default="AAPL", description="Symbol to trade")
    max_position_eur: float = Field(default=5000.0, description="Max position in EUR")
    max_daily_loss_eur: float = Field(default=500.0, description="Max daily loss in EUR")
    stop_loss_pct: float = Field(default=0.5, description="Stop-loss percentage")
    take_profit_pct: float = Field(default=1.0, description="Take-profit percentage")
    entry_order_type: Literal["MARKET", "LIMIT"] = Field(default="LIMIT")
    limit_offset_pct: float = Field(default=0.05, description="Limit offset from price")

    @field_validator("symbol")
    @classmethod
    def validate_symbol(cls, v: str) -> str:
        """Only AAPL is supported."""
        if v.upper() != "AAPL":
            raise ValueError("Only AAPL is supported")
        return v.upper()

    @field_validator("stop_loss_pct", "take_profit_pct")
    @classmethod
    def validate_percentage(cls, v: float) -> float:
        """Validate percentage is positive and reasonable."""
        if not 0.01 <= v <= 10.0:
            raise ValueError(f"Percentage must be between 0.01 and 10.0, got {v}")
        return v


class StrategySettings(BaseSettings):
    """Strategy parameters."""

    model_config = SettingsConfigDict(env_prefix="")

    vwap_pullback_tolerance: float = Field(
        default=0.002, description="VWAP pullback tolerance (0.002 = 0.2%)"
    )
    min_bars_above_vwap: int = Field(default=3, description="Min bars above VWAP for trend")
    max_spread_pct: float = Field(default=0.1, description="Max spread percentage")


class ScheduleSettings(BaseSettings):
    """Schedule settings."""

    model_config = SettingsConfigDict(env_prefix="")

    trading_start: str = Field(default="15:35", description="Trading start time (HH:MM)")
    trading_end: str = Field(default="21:55", description="Trading end time (HH:MM)")
    force_flatten_time: str = Field(default="21:58", description="Force flatten time (HH:MM)")
    timezone: str = Field(default="Europe/Zurich", description="Timezone")

    @field_validator("trading_start", "trading_end", "force_flatten_time")
    @classmethod
    def validate_time_format(cls, v: str) -> str:
        """Validate time format HH:MM."""
        try:
            parts = v.split(":")
            if len(parts) != 2:
                raise ValueError
            hour, minute = int(parts[0]), int(parts[1])
            if not (0 <= hour <= 23 and 0 <= minute <= 59):
                raise ValueError
        except (ValueError, IndexError):
            raise ValueError(f"Invalid time format: {v}. Expected HH:MM")
        return v


class LogSettings(BaseSettings):
    """Logging settings."""

    model_config = SettingsConfigDict(env_prefix="LOG_")

    level: str = Field(default="INFO", description="Log level")
    dir: str = Field(default="./logs", description="Log directory")
    json: bool = Field(default=True, description="Use JSON format")
    max_size_mb: int = Field(default=10, description="Max log file size in MB")
    backup_count: int = Field(default=5, description="Number of backup files")

    @field_validator("level")
    @classmethod
    def validate_level(cls, v: str) -> str:
        """Validate log level."""
        valid_levels = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
        if v.upper() not in valid_levels:
            raise ValueError(f"Invalid log level: {v}")
        return v.upper()


class Settings(BaseSettings):
    """Main settings aggregator."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    ibkr: IBKRSettings = Field(default_factory=IBKRSettings)
    trading: TradingSettings = Field(default_factory=TradingSettings)
    strategy: StrategySettings = Field(default_factory=StrategySettings)
    schedule: ScheduleSettings = Field(default_factory=ScheduleSettings)
    log: LogSettings = Field(default_factory=LogSettings)

    def __init__(self, **kwargs):
        """Initialize with nested settings from environment."""
        super().__init__(**kwargs)
        # Re-initialize nested settings to pick up env vars
        self.ibkr = IBKRSettings()
        self.trading = TradingSettings()
        self.strategy = StrategySettings()
        self.schedule = ScheduleSettings()
        self.log = LogSettings()

    def validate_paper_mode(self) -> None:
        """Validate paper mode consistency."""
        if not self.ibkr.paper and self.ibkr.is_paper_port:
            raise ValueError(
                f"Paper mode is disabled but port {self.ibkr.port} is a paper trading port. "
                "Set IB_PAPER=true or use a live port (7496/4001)."
            )
        if self.ibkr.paper and not self.ibkr.is_paper_port:
            raise ValueError(
                f"Paper mode is enabled but port {self.ibkr.port} is a live trading port. "
                "Set IB_PAPER=false or use a paper port (7497/4002)."
            )


def load_settings(env_file: str | Path | None = None) -> Settings:
    """Load settings from environment and .env file."""
    if env_file:
        os.environ["ENV_FILE"] = str(env_file)
    return Settings()


# Global settings instance (lazy loaded)
_settings: Settings | None = None


def get_settings() -> Settings:
    """Get or create global settings instance."""
    global _settings
    if _settings is None:
        _settings = load_settings()
    return _settings


def reset_settings() -> None:
    """Reset global settings (useful for testing)."""
    global _settings
    _settings = None
