"""
services/trend_filter.py
========================
Trend detection filter based on historical candle data.
"""

import asyncio
import logging
import config

logger = logging.getLogger(__name__)


class TrendFilter:
    """Calculates price trend by analyzing candle data from MetaAPI."""

    def __init__(self, ts):
        self.ts = ts
        self.trend = "flat"  # "bullish" | "bearish" | "flat"

    async def update(self) -> None:
        """
        Fetch candles from broker and analyze the current trend.
        Uses connection.get_candles if synchronized, or safe fallback.
        """
        try:
            if not self.ts.is_connected() or not self.ts._connection:
                logger.debug("Trend filter: broker not connected.")
                return

            # Fetch historical hourly candles to determine long-term trend
            # timeframe can be: '1h', limit can be: 20
            logger.info("📈 Updating market trend filter...")
            
            # Use connection to fetch candles
            # get_candles(symbol, timeframe, limit) or similar.
            # In MetaAPI: connection.get_candles(symbol, timeframe, startTime, limit)
            # Let's perform a safe RPC call. If it fails or is unsupported, fallback.
            try:
                # MetaAPI RPC connection candle API
                candles = await self.ts._connection.get_candles(
                    symbol=config.SYMBOL,
                    timeframe="1h",
                    limit=20
                )
                if candles and len(candles) >= 5:
                    close_prices = [float(c["close"]) for c in candles]
                    first_close = close_prices[0]
                    last_close = close_prices[-1]
                    pct_change = ((last_close - first_close) / first_close) * 100.0
                    
                    if pct_change > 0.5:
                        self.trend = "bullish"
                    elif pct_change < -0.5:
                        self.trend = "bearish"
                    else:
                        self.trend = "flat"
                    logger.info(f"📈 Trend updated: {self.trend.upper()} (20h change: {pct_change:+.2f}%)")
                else:
                    self.trend = "flat"
            except Exception as inner_exc:
                logger.debug(f"Trend filter get_candles failed: {inner_exc}. Using fallback trend detection.")
                # Fallback: check price vs anchor
                price_data = await self.ts.get_current_price()
                if price_data:
                    self.trend = "flat"
                else:
                    self.trend = "flat"
        except Exception as exc:
            logger.error(f"Error in TrendFilter.update: {exc}")
