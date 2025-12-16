"""Order placement and monitoring for EdgeX and Lighter exchanges."""
import asyncio
import logging
import time
from decimal import Decimal
from typing import Optional

from edgex_sdk import Client, OrderSide, CancelOrderParams, GetOrderBookDepthParams
from lighter.signer_client import SignerClient


class OrderManager:
    """Manages order placement and monitoring for both exchanges."""

    def __init__(self, order_book_manager, logger: logging.Logger):
        """Initialize order manager."""
        self.order_book_manager = order_book_manager
        self.logger = logger

        # EdgeX client and config
        self.edgex_client: Optional[Client] = None
        self.edgex_contract_id: Optional[str] = None
        self.edgex_tick_size: Optional[Decimal] = None
        self.edgex_order_status: Optional[str] = None
        self.edgex_client_order_id: str = ''

        # Lighter client and config
        self.lighter_client: Optional[SignerClient] = None
        self.lighter_market_index: Optional[int] = None
        self.base_amount_multiplier: Optional[int] = None
        self.price_multiplier: Optional[int] = None
        self.tick_size: Optional[Decimal] = None

        # Lighter order state
        self.lighter_order_filled = False
        self.lighter_order_price: Optional[Decimal] = None
        self.lighter_order_side: Optional[str] = None
        self.lighter_order_size: Optional[Decimal] = None

        # Order execution tracking
        self.order_execution_complete = False
        self.waiting_for_lighter_fill = False
        self.current_lighter_side: Optional[str] = None
        self.current_lighter_quantity: Optional[Decimal] = None
        self.current_lighter_quantity: Optional[Decimal] = None
        self.current_lighter_price: Optional[Decimal] = None

        # Events for latency optimization
        self.edgex_update_event = asyncio.Event()
        self.lighter_fill_event = asyncio.Event()

        # Callbacks
        self.on_order_filled: Optional[callable] = None

    def set_edgex_config(self, client: Client, contract_id: str, tick_size: Decimal):
        """Set EdgeX client and configuration."""
        self.edgex_client = client
        self.edgex_contract_id = contract_id
        self.edgex_tick_size = tick_size

    def set_lighter_config(self, client: SignerClient, market_index: int,
                           base_amount_multiplier: int, price_multiplier: int, tick_size: Decimal):
        """Set Lighter client and configuration."""
        self.lighter_client = client
        self.lighter_market_index = market_index
        self.base_amount_multiplier = base_amount_multiplier
        self.price_multiplier = price_multiplier
        self.tick_size = tick_size

    def set_callbacks(self, on_order_filled: callable = None):
        """Set callback functions."""
        self.on_order_filled = on_order_filled

    def round_to_tick(self, price: Decimal) -> Decimal:
        """Round price to tick size."""
        if self.edgex_tick_size is None:
            return price
        return (price / self.edgex_tick_size).quantize(Decimal('1')) * self.edgex_tick_size

    async def fetch_edgex_bbo_prices(self) -> tuple[Decimal, Decimal]:
        """Fetch best bid/ask prices from EdgeX using websocket data."""
        # Use WebSocket data if available
        edgex_bid, edgex_ask = self.order_book_manager.get_edgex_bbo()
        if (self.order_book_manager.edgex_order_book_ready and
                edgex_bid and edgex_ask and edgex_bid > 0 and edgex_ask > 0 and edgex_bid < edgex_ask):
            return edgex_bid, edgex_ask

        # Fallback to REST API if websocket data is not available
        self.logger.warning("WebSocket BBO data not available, falling back to REST API")
        if not self.edgex_client:
            raise Exception("EdgeX client not initialized")

        depth_params = GetOrderBookDepthParams(contract_id=self.edgex_contract_id, limit=15)
        order_book = await self.edgex_client.quote.get_order_book_depth(depth_params)
        order_book_data = order_book['data']

        order_book_entry = order_book_data[0]
        bids = order_book_entry.get('bids', [])
        asks = order_book_entry.get('asks', [])

        best_bid = Decimal(bids[0]['price']) if bids and len(bids) > 0 else Decimal('0')
        best_ask = Decimal(asks[0]['price']) if asks and len(asks) > 0 else Decimal('0')

        return best_bid, best_ask

    async def place_bbo_order(self, side: str, quantity: Decimal) -> str:
        """Place a BBO order on EdgeX."""
        best_bid, best_ask = await self.fetch_edgex_bbo_prices()

        if side.lower() == 'buy':
            order_price = best_ask - self.edgex_tick_size
            order_side = OrderSide.BUY
        else:
            order_price = best_bid + self.edgex_tick_size
            order_side = OrderSide.SELL

        self.edgex_client_order_id = str(int(time.time() * 1000))
        order_result = await self.edgex_client.create_limit_order(
            contract_id=self.edgex_contract_id,
            size=str(quantity),
            price=str(self.round_to_tick(order_price)),
            side=order_side,
            post_only=True,
            client_order_id=self.edgex_client_order_id
        )

        if not order_result or 'data' not in order_result:
            raise Exception("Failed to place order")

        order_id = order_result['data'].get('orderId')
        if not order_id:
            raise Exception("No order ID in response")

        return order_id

    async def place_edgex_post_only_order(self, side: str, quantity: Decimal, stop_flag) -> bool:
        """Place a post-only order on EdgeX."""
        if not self.edgex_client:
            raise Exception("EdgeX client not initialized")

        self.edgex_order_status = None
        self.edgex_update_event.clear()
        self.logger.info(f"[OPEN] [EdgeX] [{side}] Placing EdgeX POST-ONLY order")
        order_id = await self.place_bbo_order(side, quantity)

        start_time = time.time()
        while not stop_flag:
            if self.edgex_order_status == 'CANCELED':
                return False
            elif self.edgex_order_status in ['NEW', 'OPEN', 'PENDING', 'CANCELING', 'PARTIALLY_FILLED']:
                # Wait for update event with small timeout instead of sleep
                try:
                    await asyncio.wait_for(self.edgex_update_event.wait(), timeout=0.1)
                    self.edgex_update_event.clear()
                except asyncio.TimeoutError:
                    pass  # Continue loop to check overall timeout
                if time.time() - start_time > 5:
                    try:
                        cancel_params = CancelOrderParams(order_id=order_id)
                        cancel_result = await self.edgex_client.cancel_order(cancel_params)
                        if not cancel_result or 'data' not in cancel_result:
                            self.logger.error("❌ Error canceling EdgeX order")
                    except Exception as e:
                        self.logger.error(f"❌ Error canceling EdgeX order: {e}")
            elif self.edgex_order_status == 'FILLED':
                break
            else:
                if self.edgex_order_status is not None:
                    self.logger.error(f"❌ Unknown EdgeX order status: {self.edgex_order_status}")
                    return False
                else:
                    await asyncio.sleep(0.5)
        return True

    def handle_edgex_order_update(self, order_data: dict):
        """Handle EdgeX order update."""
        side = order_data.get('side', '').lower()
        filled_size = order_data.get('filled_size')
        price = order_data.get('price', '0')

        if side == 'buy':
            lighter_side = 'sell'
        else:
            lighter_side = 'buy'

        self.current_lighter_side = lighter_side
        self.current_lighter_quantity = filled_size
        self.current_lighter_price = Decimal(price)
        self.waiting_for_lighter_fill = True

    def update_edgex_order_status(self, status: str):
        """Update EdgeX order status."""
        self.edgex_order_status = status
        self.edgex_update_event.set()

    async def place_lighter_market_order(self, lighter_side: str, quantity: Decimal,
                                         price: Decimal, stop_flag) -> Optional[str]:
        """Place a market order on Lighter."""
        if not self.lighter_client:
            raise Exception("Lighter client not initialized")

        best_bid, best_ask = self.order_book_manager.get_lighter_best_levels()
        if not best_bid or not best_ask:
            raise Exception("Lighter order book not ready")

        if lighter_side.lower() == 'buy':
            order_type = "CLOSE"
            is_ask = False
            price = best_ask[0] * Decimal('1.002')
        else:
            order_type = "OPEN"
            is_ask = True
            price = best_bid[0] * Decimal('0.998')

        self.lighter_order_filled = False
        self.lighter_order_price = price
        self.lighter_order_side = lighter_side
        self.lighter_order_size = quantity

        try:
            client_order_index = int(time.time() * 1000)
            tx_info, error = self.lighter_client.sign_create_order(
                market_index=self.lighter_market_index,
                client_order_index=client_order_index,
                base_amount=int(quantity * self.base_amount_multiplier),
                price=int(price * self.price_multiplier),
                is_ask=is_ask,
                order_type=self.lighter_client.ORDER_TYPE_LIMIT,
                time_in_force=self.lighter_client.ORDER_TIME_IN_FORCE_GOOD_TILL_TIME,
                reduce_only=False,
                trigger_price=0,
            )
            if error is not None:
                raise Exception(f"Sign error: {error}")

            tx_hash = await self.lighter_client.send_tx(
                tx_type=self.lighter_client.TX_TYPE_CREATE_ORDER,
                tx_info=tx_info
            )

            self.logger.info(f"[{client_order_index}] [{order_type}] [Lighter] [OPEN]: {quantity}")

            await self.monitor_lighter_order(client_order_index, stop_flag)

            return tx_hash
        except Exception as e:
            self.logger.error(f"❌ Error placing Lighter order: {e}")
            return None

    async def monitor_lighter_order(self, client_order_index: int, stop_flag):
        """Monitor Lighter order and wait for fill."""
        start_time = time.time()
        self.lighter_fill_event.clear()
        
        while not self.lighter_order_filled and not stop_flag:
            if time.time() - start_time > 30:
                self.logger.error(
                    f"❌ Timeout waiting for Lighter order fill after {time.time() - start_time:.1f}s")
                self.logger.error("🛑 CRITICAL: Order timeout. State indeterminate. NOT marking as filled.")
                # self.lighter_order_filled = True  <-- REMOVED DANGEROUS FALLBACK
                self.waiting_for_lighter_fill = False # Stop waiting
                # self.order_execution_complete = True # Do not complete execution?
                # If we don't complete, the bot might hang or retry?
                # Better to leave execution as incomplete so it might not process next steps assuming success.
                break

            try:
                # Wait for fill event with timeout
                await asyncio.wait_for(self.lighter_fill_event.wait(), timeout=0.1)
            except asyncio.TimeoutError:
                pass

    def handle_lighter_order_filled(self, order_data: dict):
        """Handle Lighter order fill notification."""
        try:
            order_data["avg_filled_price"] = (
                Decimal(order_data["filled_quote_amount"]) /
                Decimal(order_data["filled_base_amount"])
            )
            if order_data["is_ask"]:
                order_data["side"] = "SHORT"
                order_type = "OPEN"
            else:
                order_data["side"] = "LONG"
                order_type = "CLOSE"

            client_order_index = order_data["client_order_id"]

            self.logger.info(
                f"[{client_order_index}] [{order_type}] [Lighter] [FILLED]: "
                f"{order_data['filled_base_amount']} @ {order_data['avg_filled_price']}")

            if self.on_order_filled:
                self.on_order_filled(order_data)

            self.lighter_order_filled = True
            self.order_execution_complete = True
            self.lighter_fill_event.set()

        except Exception as e:
            self.logger.error(f"Error handling Lighter order result: {e}")

    def get_edgex_client_order_id(self) -> str:
        """Get current EdgeX client order ID."""
        return self.edgex_client_order_id
