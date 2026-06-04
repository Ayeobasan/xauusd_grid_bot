"""
services/volatility_service.py
==============================
Volatility measurement service using candle data.
"""

import asyncio
import logging
import math
import config

logger = logging.getLogger(__name__)


class VolatilityService:
    """Calculates price volatility based on candle ranges and standard deviation."""

    def __init__(self, ts):
        self.ts = ts
        self.volatility_pips = 0.0

    async def update(self) -> None:
        """
        Fetch candles from broker and update the volatility measure.
        """
        try:
            if not self.ts.is_connected() or not self.ts._connection:
                logger.debug("Volatility service: broker not connected.")
                return

            logger.info("⚡ Updating market volatility metric...")
            
            try:
                # Fetch hourly candles to measure recent volatility
                candles = await self.ts._connection.get_candles(
                    symbol=config.SYMBOL,
                    timeframe="1h",
                    limit=14
                )
                if candles and len(candles) >= 2:
                    # Calculate ATR-like average of candle ranges (high - low)
                    ranges = []
                    for c in candles:
                        high = float(c["high"])
                        low = float(c["low"])
                        ranges.append(high - low)
                    
                    avg_range = sum(ranges) / len(ranges)
                    self.volatility_pips = round(avg_range / config.PIP_SIZE, 1)
                    logger.info(f"⚡ Volatility updated: {self.volatility_pips:.1f} pips (14h average range)")
                else:
                    self.volatility_pips = 0.0
            except Exception as inner_exc:
                logger.debug(f"Volatility service get_candles failed: {inner_exc}. Volatility set to 0.0")
                self.volatility_pips = 0.0
        except Exception as exc:
            logger.error(f"Error in VolatilityService.update: {exc}")
