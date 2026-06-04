"""
services/trading_service.py
============================
Clean wrapper around MetaAPI Cloud SDK.
All broker communication goes through this class so the rest of the
codebase stays broker-agnostic and easy to unit-test.
"""

import asyncio
import logging
from typing import Optional

from metaapi_cloud_sdk import MetaApi

import config

logger = logging.getLogger(__name__)


class TradingService:
    """Handles all MetaAPI operations: connection, price feeds, order execution."""

    def __init__(self):
        self._api:        Optional[MetaApi] = None
        self._connection                    = None
        self._account                       = None

    # ─── Connection lifecycle ─────────────────────────────────────────────────

    async def connect(self) -> bool:
        """
        Connect to MetaAPI, deploy the account if needed, and wait for full
        terminal synchronisation before returning.
        """
        try:
            self._api     = MetaApi(config.META_API_TOKEN)
            self._account = await self._api.metatrader_account_api.get_account(config.ACCOUNT_ID)

            if self._account.state not in ("DEPLOYING", "DEPLOYED"):
                logger.info("Deploying MetaAPI account — this may take a moment...")
                await self._account.deploy()
                await self._account.wait_deployed()

            self._connection = self._account.get_rpc_connection()
            await self._connection.connect()
            await self._connection.wait_synchronized()

            logger.info("✅ MetaAPI connected and synchronised.")
            return True

        except Exception as exc:
            logger.critical(f"❌ MetaAPI connection failed: {exc}")
            return False

    async def disconnect(self) -> None:
        if self._connection:
            await self._connection.close()
        self._connection = None
        logger.info("🔌 MetaAPI connection closed.")

    def is_connected(self) -> bool:
        """Returns True if the RPC connection object exists."""
        return self._connection is not None

    # ─── Market data ─────────────────────────────────────────────────────────

    async def get_current_price(self) -> Optional[dict]:
        """Returns {'bid': float, 'ask': float} or None on error."""
        try:
            p = await self._connection.get_symbol_price(config.SYMBOL)
            return {"bid": float(p["bid"]), "ask": float(p["ask"])}
        except Exception as exc:
            logger.error(f"get_current_price failed: {exc}")
            return None

    async def get_spread_pips(self) -> float:
        """Returns current spread in pips (config.MAX_SPREAD_PIPS + 1 on error)."""
        price = await self.get_current_price()
        if not price:
            return config.MAX_SPREAD_PIPS + 1
        return round((price["ask"] - price["bid"]) / config.PIP_SIZE, 1)

    async def get_account_info(self) -> Optional[dict]:
        """Returns full account info dict (balance, equity, margin, etc.)."""
        try:
            return await self._connection.get_account_information()
        except Exception as exc:
            logger.error(f"get_account_info failed: {exc}")
            return None

    # ─── Position & order queries ─────────────────────────────────────────────

    async def get_open_positions(self) -> list:
        """Returns only this bot's open positions on XAUUSD (filtered by magic)."""
        try:
            all_pos = await self._connection.get_positions()
            return [
                p for p in all_pos
                if p.get("symbol") == config.SYMBOL
                and p.get("magic")  == config.MAGIC_NUMBER
            ]
        except Exception as exc:
            logger.error(f"get_open_positions failed: {exc}")
            return []

    async def get_pending_orders(self) -> list:
        """Returns only this bot's pending orders on XAUUSD (filtered by magic)."""
        try:
            all_orders = await self._connection.get_orders()
            return [
                o for o in all_orders
                if o.get("symbol") == config.SYMBOL
                and o.get("magic")  == config.MAGIC_NUMBER
            ]
        except Exception as exc:
            logger.error(f"get_pending_orders failed: {exc}")
            return []

    async def get_history_deals(self, limit: int = 50) -> list:
        """Returns the most recent deals for this bot's magic number."""
        try:
            # Fetch deals for the last 24 hours to be safe
            from datetime import datetime, timedelta
            start_time = datetime.utcnow() - timedelta(hours=24)
            
            deals = await self._connection.get_deals_by_time_range(start_time, datetime.utcnow())
            return [
                d for d in deals
                if d.get("magic") == config.MAGIC_NUMBER
                and d.get("symbol") == config.SYMBOL
            ]
        except Exception as exc:
            logger.error(f"get_history_deals failed: {exc}")
            return []

    # ─── Order placement ──────────────────────────────────────────────────────

    async def place_buy_limit(self, price: float, lot: float, level: int, cycle: int) -> Optional[str]:
        """
        Places a BUY LIMIT order at the specified price.
        Returns the order ID string, or None if all retries fail.
        """
        comment = f"GRID_BUY_L{level}_C{cycle}"
        for attempt in range(1, config.ORDER_RETRY_ATTEMPTS + 1):
            try:
                # Calculate TP/SL if enabled
                tp = round(price + (config.HARD_TP_PIPS * config.PIP_SIZE), 2) if config.HARD_TP_PIPS > 0 else 0
                sl = round(price - (config.HARD_SL_PIPS * config.PIP_SIZE), 2) if config.HARD_SL_PIPS > 0 else 0

                result = await self._connection.create_limit_buy_order(
                    symbol     = config.SYMBOL,
                    volume     = lot,
                    open_price = round(price, 2),
                    stop_loss  = sl,
                    take_profit= tp,
                    options    = {"magic": config.MAGIC_NUMBER, "comment": comment},
                )
                oid = result.get("orderId")
                logger.info(f"📥 BUY  LIMIT L{level} | Lot {lot:5.2f} | @ {price:.2f} | TP {tp or 'Off'} | SL {sl or 'Off'} | ID {oid}")
                return oid
            except Exception as exc:
                logger.warning(f"BUY LIMIT attempt {attempt}/{config.ORDER_RETRY_ATTEMPTS} failed: {exc}")
                if attempt < config.ORDER_RETRY_ATTEMPTS:
                    await asyncio.sleep(config.ORDER_RETRY_DELAY_SEC)
        logger.error(f"BUY LIMIT L{level} @ {price:.2f} — all retries exhausted.")
        return None

    async def place_sell_limit(self, price: float, lot: float, level: int, cycle: int) -> Optional[str]:
        """
        Places a SELL LIMIT order at the specified price.
        Returns the order ID string, or None if all retries fail.
        """
        comment = f"GRID_SELL_L{level}_C{cycle}"
        for attempt in range(1, config.ORDER_RETRY_ATTEMPTS + 1):
            try:
                # Calculate TP/SL if enabled
                tp = round(price - (config.HARD_TP_PIPS * config.PIP_SIZE), 2) if config.HARD_TP_PIPS > 0 else 0
                sl = round(price + (config.HARD_SL_PIPS * config.PIP_SIZE), 2) if config.HARD_SL_PIPS > 0 else 0

                result = await self._connection.create_limit_sell_order(
                    symbol     = config.SYMBOL,
                    volume     = lot,
                    open_price = round(price, 2),
                    stop_loss  = sl,
                    take_profit= tp,
                    options    = {"magic": config.MAGIC_NUMBER, "comment": comment},
                )
                oid = result.get("orderId")
                logger.info(f"📤 SELL LIMIT L{level} | Lot {lot:5.2f} | @ {price:.2f} | TP {tp or 'Off'} | SL {sl or 'Off'} | ID {oid}")
                return oid
            except Exception as exc:
                logger.warning(f"SELL LIMIT attempt {attempt}/{config.ORDER_RETRY_ATTEMPTS} failed: {exc}")
                if attempt < config.ORDER_RETRY_ATTEMPTS:
                    await asyncio.sleep(config.ORDER_RETRY_DELAY_SEC)
        logger.error(f"SELL LIMIT L{level} @ {price:.2f} — all retries exhausted.")
        return None

    # ─── Position / order management ─────────────────────────────────────────

    async def close_position(self, position_id: str) -> bool:
        """Closes an open position by ID. Returns True on success."""
        try:
            await self._connection.close_position(position_id)
            logger.info(f"✅ Closed position {position_id}")
            return True
        except Exception as exc:
            logger.error(f"close_position({position_id}) failed: {exc}")
            return False

    async def cancel_order(self, order_id: str) -> bool:
        """Cancels a pending order by ID. Returns True on success."""
        try:
            await self._connection.cancel_order(order_id)
            logger.info(f"🗑️  Cancelled order {order_id}")
            return True
        except Exception as exc:
            logger.error(f"cancel_order({order_id}) failed: {exc}")
            return False
