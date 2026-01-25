"""Order execution module for bracket orders and position management."""

import asyncio
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Optional, Callable

import ib_async as ib
import structlog

from bot.config import Settings, get_settings
from bot.ibkr_client import IBKRClient

logger = structlog.get_logger(__name__)


class OrderStatus(Enum):
    """Order status states."""

    PENDING = "pending"
    SUBMITTED = "submitted"
    FILLED = "filled"
    CANCELLED = "cancelled"
    ERROR = "error"


@dataclass
class BracketOrderIds:
    """IDs for bracket order components."""

    parent_id: int
    take_profit_id: int
    stop_loss_id: int


@dataclass
class OrderState:
    """Track state of an order."""

    order_id: int
    status: OrderStatus = OrderStatus.PENDING
    filled_quantity: float = 0.0
    avg_fill_price: float = 0.0
    last_update: datetime = field(default_factory=datetime.now)
    error_message: str = ""


@dataclass
class BracketOrderState:
    """State of a bracket order (parent + children)."""

    parent: OrderState
    take_profit: OrderState
    stop_loss: OrderState
    entry_price: float = 0.0
    quantity: int = 0
    created_at: datetime = field(default_factory=datetime.now)

    @property
    def is_filled(self) -> bool:
        """Check if parent order is filled."""
        return self.parent.status == OrderStatus.FILLED

    @property
    def is_closed(self) -> bool:
        """Check if position is closed (TP or SL hit)."""
        return (
            self.take_profit.status == OrderStatus.FILLED
            or self.stop_loss.status == OrderStatus.FILLED
        )

    @property
    def exit_reason(self) -> str:
        """Get reason for exit if closed."""
        if self.take_profit.status == OrderStatus.FILLED:
            return "TAKE_PROFIT"
        if self.stop_loss.status == OrderStatus.FILLED:
            return "STOP_LOSS"
        return ""

    @property
    def exit_price(self) -> float:
        """Get exit price if closed."""
        if self.take_profit.status == OrderStatus.FILLED:
            return self.take_profit.avg_fill_price
        if self.stop_loss.status == OrderStatus.FILLED:
            return self.stop_loss.avg_fill_price
        return 0.0


class ExecutionManager:
    """
    Manages order execution for the trading bot.

    Handles:
    - Bracket order placement (parent + TP + SL)
    - Order status tracking
    - Position flattening
    - Order cancellation
    """

    def __init__(self, client: IBKRClient, settings: Settings | None = None):
        """Initialize execution manager."""
        self.client = client
        self.settings = settings or get_settings()
        self.ib = client.ib
        self.current_bracket: BracketOrderState | None = None
        self._order_callbacks: list[Callable[[OrderState], None]] = []
        self._fill_callbacks: list[Callable[[BracketOrderState], None]] = []

        # Register order event handlers
        self.ib.orderStatusEvent += self._on_order_status
        self.ib.execDetailsEvent += self._on_execution

    def on_order_update(self, callback: Callable[[OrderState], None]) -> None:
        """Register callback for order status updates."""
        self._order_callbacks.append(callback)

    def on_fill(self, callback: Callable[[BracketOrderState], None]) -> None:
        """Register callback for order fills."""
        self._fill_callbacks.append(callback)

    async def place_bracket_order(
        self,
        quantity: int,
        entry_price: float,
        take_profit_price: float,
        stop_loss_price: float,
        use_market_entry: bool = False,
    ) -> BracketOrderState | None:
        """
        Place a bracket order (parent + take-profit + stop-loss).

        Args:
            quantity: Number of shares
            entry_price: Limit price for entry (ignored if use_market_entry)
            take_profit_price: Take-profit limit price
            stop_loss_price: Stop-loss trigger price
            use_market_entry: Use market order for entry

        Returns:
            BracketOrderState if successful, None otherwise
        """
        contract = self.client.contract
        if not contract:
            logger.error("no_contract_for_order")
            return None

        # Generate order IDs
        parent_id = self.ib.client.getReqId()
        tp_id = self.ib.client.getReqId()
        sl_id = self.ib.client.getReqId()

        logger.info(
            "placing_bracket_order",
            quantity=quantity,
            entry_price=round(entry_price, 2),
            take_profit=round(take_profit_price, 2),
            stop_loss=round(stop_loss_price, 2),
            market_entry=use_market_entry,
        )

        # Parent order (entry)
        if use_market_entry:
            parent = ib.Order(
                orderId=parent_id,
                action="BUY",
                orderType="MKT",
                totalQuantity=quantity,
                transmit=False,  # Don't transmit yet
                tif="DAY",
            )
        else:
            parent = ib.Order(
                orderId=parent_id,
                action="BUY",
                orderType="LMT",
                totalQuantity=quantity,
                lmtPrice=round(entry_price, 2),
                transmit=False,
                tif="DAY",
            )

        # Take-profit order (limit sell)
        take_profit = ib.Order(
            orderId=tp_id,
            action="SELL",
            orderType="LMT",
            totalQuantity=quantity,
            lmtPrice=round(take_profit_price, 2),
            parentId=parent_id,
            transmit=False,
            tif="GTC",  # Good till cancelled
        )

        # Stop-loss order (stop sell)
        stop_loss = ib.Order(
            orderId=sl_id,
            action="SELL",
            orderType="STP",
            totalQuantity=quantity,
            auxPrice=round(stop_loss_price, 2),  # Stop trigger price
            parentId=parent_id,
            transmit=True,  # Transmit entire bracket when this is placed
            tif="GTC",
        )

        try:
            # Place all orders
            parent_trade = self.ib.placeOrder(contract, parent)
            tp_trade = self.ib.placeOrder(contract, take_profit)
            sl_trade = self.ib.placeOrder(contract, stop_loss)

            # Wait briefly for orders to be acknowledged
            await asyncio.sleep(0.5)

            # Create bracket state
            self.current_bracket = BracketOrderState(
                parent=OrderState(order_id=parent_id, status=OrderStatus.SUBMITTED),
                take_profit=OrderState(order_id=tp_id, status=OrderStatus.PENDING),
                stop_loss=OrderState(order_id=sl_id, status=OrderStatus.PENDING),
                entry_price=entry_price,
                quantity=quantity,
            )

            logger.info(
                "bracket_order_placed",
                parent_id=parent_id,
                tp_id=tp_id,
                sl_id=sl_id,
            )

            return self.current_bracket

        except Exception as e:
            logger.error("bracket_order_failed", error=str(e))
            return None

    async def cancel_bracket_order(self) -> bool:
        """Cancel the current bracket order."""
        if not self.current_bracket:
            logger.warning("no_bracket_to_cancel")
            return False

        try:
            # Cancel parent if not filled
            if self.current_bracket.parent.status != OrderStatus.FILLED:
                order = ib.Order(orderId=self.current_bracket.parent.order_id)
                self.ib.cancelOrder(order)
                logger.info("parent_order_cancelled", order_id=self.current_bracket.parent.order_id)

            # Cancel children
            tp_order = ib.Order(orderId=self.current_bracket.take_profit.order_id)
            sl_order = ib.Order(orderId=self.current_bracket.stop_loss.order_id)

            self.ib.cancelOrder(tp_order)
            self.ib.cancelOrder(sl_order)

            logger.info(
                "child_orders_cancelled",
                tp_id=self.current_bracket.take_profit.order_id,
                sl_id=self.current_bracket.stop_loss.order_id,
            )

            await asyncio.sleep(0.5)
            return True

        except Exception as e:
            logger.error("cancel_bracket_failed", error=str(e))
            return False

    async def flatten_position(self) -> float:
        """
        Flatten any open position with a market order.

        Returns:
            Fill price if successful, 0.0 otherwise
        """
        contract = self.client.contract
        if not contract:
            logger.error("no_contract_for_flatten")
            return 0.0

        # Get current position
        await self.client.update_positions()
        position = self.client.get_position("AAPL")

        if not position or position.quantity == 0:
            logger.info("no_position_to_flatten")
            return 0.0

        quantity = abs(int(position.quantity))
        action = "SELL" if position.quantity > 0 else "BUY"

        logger.info(
            "flattening_position",
            quantity=quantity,
            action=action,
        )

        # Cancel any existing orders first
        if self.current_bracket:
            await self.cancel_bracket_order()

        # Place market order to flatten
        flatten_order = ib.Order(
            action=action,
            orderType="MKT",
            totalQuantity=quantity,
            tif="IOC",  # Immediate or cancel
        )

        try:
            trade = self.ib.placeOrder(contract, flatten_order)

            # Wait for fill
            for _ in range(10):  # Max 5 seconds
                await asyncio.sleep(0.5)
                if trade.orderStatus.status == "Filled":
                    fill_price = trade.orderStatus.avgFillPrice
                    logger.info(
                        "position_flattened",
                        fill_price=round(fill_price, 2),
                        quantity=quantity,
                    )
                    return fill_price

            logger.warning("flatten_timeout")
            return 0.0

        except Exception as e:
            logger.error("flatten_failed", error=str(e))
            return 0.0

    async def wait_for_fill(self, timeout: float = 30.0) -> bool:
        """
        Wait for the parent order to be filled.

        Args:
            timeout: Maximum time to wait in seconds

        Returns:
            True if filled, False otherwise
        """
        if not self.current_bracket:
            return False

        start_time = asyncio.get_event_loop().time()

        while (asyncio.get_event_loop().time() - start_time) < timeout:
            if self.current_bracket.parent.status == OrderStatus.FILLED:
                return True
            if self.current_bracket.parent.status == OrderStatus.CANCELLED:
                return False
            if self.current_bracket.parent.status == OrderStatus.ERROR:
                return False
            await asyncio.sleep(0.1)

        logger.warning("fill_timeout", timeout=timeout)
        return False

    async def wait_for_exit(self) -> str:
        """
        Wait for position to exit via TP or SL.

        Returns:
            Exit reason ("TAKE_PROFIT", "STOP_LOSS", "CANCELLED", "ERROR")
        """
        if not self.current_bracket:
            return "NO_POSITION"

        while True:
            if self.current_bracket.is_closed:
                return self.current_bracket.exit_reason

            if (
                self.current_bracket.take_profit.status == OrderStatus.CANCELLED
                and self.current_bracket.stop_loss.status == OrderStatus.CANCELLED
            ):
                return "CANCELLED"

            await asyncio.sleep(0.1)

    def get_fill_price(self) -> float:
        """Get the fill price of the parent order."""
        if self.current_bracket and self.current_bracket.parent.status == OrderStatus.FILLED:
            return self.current_bracket.parent.avg_fill_price
        return 0.0

    def _on_order_status(self, trade: ib.Trade) -> None:
        """Handle order status updates."""
        if not self.current_bracket:
            return

        order_id = trade.order.orderId
        status_str = trade.orderStatus.status
        filled = trade.orderStatus.filled
        avg_price = trade.orderStatus.avgFillPrice

        # Map IB status to our status
        status_map = {
            "PendingSubmit": OrderStatus.PENDING,
            "PreSubmitted": OrderStatus.SUBMITTED,
            "Submitted": OrderStatus.SUBMITTED,
            "Filled": OrderStatus.FILLED,
            "Cancelled": OrderStatus.CANCELLED,
            "ApiCancelled": OrderStatus.CANCELLED,
            "Error": OrderStatus.ERROR,
        }
        status = status_map.get(status_str, OrderStatus.PENDING)

        # Update appropriate order state
        order_state = None
        order_type = ""

        if order_id == self.current_bracket.parent.order_id:
            order_state = self.current_bracket.parent
            order_type = "parent"
        elif order_id == self.current_bracket.take_profit.order_id:
            order_state = self.current_bracket.take_profit
            order_type = "take_profit"
        elif order_id == self.current_bracket.stop_loss.order_id:
            order_state = self.current_bracket.stop_loss
            order_type = "stop_loss"

        if order_state:
            order_state.status = status
            order_state.filled_quantity = filled
            order_state.avg_fill_price = avg_price
            order_state.last_update = datetime.now()

            logger.debug(
                "order_status_update",
                order_type=order_type,
                order_id=order_id,
                status=status.value,
                filled=filled,
                avg_price=avg_price,
            )

            # Notify callbacks
            for callback in self._order_callbacks:
                try:
                    callback(order_state)
                except Exception as e:
                    logger.error("order_callback_error", error=str(e))

            # Check for fills
            if status == OrderStatus.FILLED:
                for callback in self._fill_callbacks:
                    try:
                        callback(self.current_bracket)
                    except Exception as e:
                        logger.error("fill_callback_error", error=str(e))

    def _on_execution(self, trade: ib.Trade, fill: ib.Fill) -> None:
        """Handle execution details."""
        logger.info(
            "execution_received",
            symbol=fill.contract.symbol,
            side=fill.execution.side,
            shares=fill.execution.shares,
            price=fill.execution.price,
            time=str(fill.execution.time),
        )

    def has_open_orders(self) -> bool:
        """Check if there are any open orders."""
        if not self.current_bracket:
            return False

        return (
            self.current_bracket.parent.status in (OrderStatus.PENDING, OrderStatus.SUBMITTED)
            or (
                self.current_bracket.is_filled
                and not self.current_bracket.is_closed
            )
        )

    def get_order_status(self) -> dict:
        """Get current order status summary."""
        if not self.current_bracket:
            return {"has_orders": False}

        return {
            "has_orders": True,
            "parent": {
                "order_id": self.current_bracket.parent.order_id,
                "status": self.current_bracket.parent.status.value,
                "filled": self.current_bracket.parent.filled_quantity,
                "avg_price": self.current_bracket.parent.avg_fill_price,
            },
            "take_profit": {
                "order_id": self.current_bracket.take_profit.order_id,
                "status": self.current_bracket.take_profit.status.value,
            },
            "stop_loss": {
                "order_id": self.current_bracket.stop_loss.order_id,
                "status": self.current_bracket.stop_loss.status.value,
            },
            "is_filled": self.current_bracket.is_filled,
            "is_closed": self.current_bracket.is_closed,
        }


def create_execution_manager(
    client: IBKRClient, settings: Settings | None = None
) -> ExecutionManager:
    """Factory function to create execution manager."""
    return ExecutionManager(client, settings)
