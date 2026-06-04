"""
core/engine.py
==============
Main execution loop of the XAUUSD Symmetric Grid Bot.

Tick sequence (every LOOP_INTERVAL_SECONDS):
  1. Fetch live price, account info, open positions & orders.
  2. Run risk guards — skip / halt if any breach.
  3. Sync fills — detect pending orders that became positions.
  4. Check buy-side net P&L → close & reset if profit target hit.
  5. Check sell-side net P&L → close & reset if profit target hit.
  6. Re-place any grid level whose order/position disappeared unexpectedly.
  7. Save state to disk.
  8. Log a compact status line.
  9. Sleep LOOP_INTERVAL_SECONDS and repeat.
"""

import asyncio
import logging
from datetime import date, datetime, timedelta

import config
from core.grid_state import GridState, load_state, save_state, STATUS_PENDING, STATUS_FILLED, STATUS_CLOSED, STATUS_ERROR
from logic.grid_manager import GridManager
from management.risk_manager import RiskManager
from services.trading_service import TradingService
from services.trend_filter import TrendFilter
from services.volatility_service import VolatilityService

logger = logging.getLogger(__name__)


class GridEngine:
    """Bootstraps all components and drives the main async loop."""

    def __init__(self):
        self.ts:      TradingService = TradingService()
        self.risk:    RiskManager    = RiskManager()
        self.state:   GridState      = load_state()
        self.gm:      GridManager    = None   # Created after state is loaded
        self._lock:   asyncio.Lock   = asyncio.Lock()
        
        # New York close session reset calculation (22:00 UTC)
        self._trading_day = (datetime.utcnow() - timedelta(hours=22)).date()
        
        # Background analytical services
        self.trend_filter = TrendFilter(self.ts)
        self.volatility_service = VolatilityService(self.ts)
        self._bg_tasks = set()
        self._has_notified_halt = False

    # ─── Startup ─────────────────────────────────────────────────────────────

    async def start(self) -> None:
        """Connect to broker, reconcile or initialise, then enter the loop."""

        logger.info("=" * 60)
        logger.info("   XAUUSD Symmetric Grid Bot — Starting Up")
        logger.info("=" * 60)

        # Step 1: Connect to MetaAPI
        connected = await self.ts.connect()
        if not connected:
            logger.critical("Cannot start — broker connection failed.")
            return

        # Step 2: Fetch initial account info
        account_info = await self.ts.get_account_info()
        if not account_info:
            logger.critical("Cannot start — failed to fetch account info.")
            await self.ts.disconnect()
            return

        balance = account_info.get("balance", 0.0)
        equity  = account_info.get("equity",  0.0)
        logger.info(f"💼 Account | Balance: ${balance:,.2f} | Equity: ${equity:,.2f}")

        # Step 3: Build the GridManager
        self.gm = GridManager(self.ts, self.state)

        # Step 4: Reconcile existing state OR deploy fresh grid
        should_deploy_fresh = not (self.state.is_active and self.state.buy_levels)

        if not should_deploy_fresh:
            logger.info("📂 Existing grid state detected — reconciling with broker...")
            await self.gm.reconcile_with_broker()

            # Safeguard: if all levels are closed after reconciliation, we're stuck
            all_closed = all(
                lv.status == STATUS_CLOSED
                for lv in self.state.buy_levels + self.state.sell_levels
            )
            if all_closed:
                logger.info("⚠️  Reconciliation resulted in a dead grid (all levels closed) — re-deploying.")
                should_deploy_fresh = True

        if should_deploy_fresh:
            logger.info("🆕 Deploying fresh symmetric grid...")
            price_data = await self.ts.get_current_price()
            if not price_data:
                logger.critical("Cannot start — failed to fetch current price.")
                await self.ts.disconnect()
                return
            anchor = round((price_data["bid"] + price_data["ask"]) / 2, 2)
            await self.gm.initialize_grid(anchor=anchor, balance=balance, equity=equity)

        # Step 5: Calibrate risk manager
        self.risk.set_daily_start_balance(
            self.state.daily_start_balance or balance
        )

        # Step 6: Start background tasks for trend and volatility updates
        trend_task = asyncio.create_task(self._update_trend_loop())
        vol_task = asyncio.create_task(self._update_volatility_loop())
        self._bg_tasks.add(trend_task)
        self._bg_tasks.add(vol_task)
        trend_task.add_done_callback(self._bg_tasks.discard)
        vol_task.add_done_callback(self._bg_tasks.discard)

        logger.info("🚀 Grid bot is live. Entering main loop...")
        await self._run_loop()

    async def _update_trend_loop(self) -> None:
        while True:
            try:
                await self.trend_filter.update()
            except Exception as e:
                logger.error(f"Error in trend loop: {e}")
            await asyncio.sleep(60)

    async def _update_volatility_loop(self) -> None:
        while True:
            try:
                await self.volatility_service.update()
            except Exception as e:
                logger.error(f"Error in volatility loop: {e}")
            await asyncio.sleep(60)

    # ─── Main loop ────────────────────────────────────────────────────────────

    async def _run_loop(self) -> None:
        while True:
            try:
                # Ensure connection is active before each tick
                if not self.ts.is_connected():
                    logger.warning("🔌 Connection lost. Attempting to reconnect...")
                    if await self.ts.connect():
                        logger.info("✅ Reconnected successfully.")
                    else:
                        logger.error("❌ Reconnection failed. Retrying in next cycle.")
                        await asyncio.sleep(config.LOOP_INTERVAL_SECONDS)
                        continue

                async with self._lock:
                    await self._tick()

            except asyncio.CancelledError:
                logger.info("🛑 Loop cancelled — shutting down gracefully.")
                # Cancel background loops
                for task in self._bg_tasks:
                    task.cancel()
                await self.ts.disconnect()
                break
            except Exception as exc:
                logger.error(f"Unhandled tick error: {exc}", exc_info=True)
                # If we hit the packet queue error, force a disconnect so we reconnect next loop
                if "packet queue is empty" in str(exc).lower():
                    logger.warning("⚠️ MetaAPI packet queue error detected. Forcing reset...")
                    await self.ts.disconnect()

            await asyncio.sleep(config.LOOP_INTERVAL_SECONDS)

    # ─── Single tick ──────────────────────────────────────────────────────────

    async def _tick(self) -> None:
        """One complete evaluation cycle."""

        # ── 22:00 UTC (NY Close) reset of daily balance tracker ───────────────
        current_trading_day = (datetime.utcnow() - timedelta(hours=22)).date()
        if current_trading_day != self._trading_day:
            self._trading_day = current_trading_day
            acct = await self.ts.get_account_info()
            if acct:
                self.risk.set_daily_start_balance(acct.get("balance", 0.0))
                self.state.daily_start_balance = acct.get("balance", 0.0)
                save_state(self.state)

        # ── 1. Fetch live data (In Parallel) ──────────────────────────────────
        price_data, account_info, positions, live_orders = await asyncio.gather(
            self.ts.get_current_price(),
            self.ts.get_account_info(),
            self.ts.get_open_positions(),
            self.ts.get_pending_orders(),
        )

        if not price_data or not account_info:
            logger.warning("⚠️  Skipping tick — failed to fetch live data.")
            return

        bid     = price_data["bid"]
        ask     = price_data["ask"]
        mid     = round((bid + ask) / 2, 2)
        equity  = account_info.get("equity", 0.0)
        balance = account_info.get("balance", 0.0)

        # Calculate spread in-memory to save an API call
        spread_pips = round((ask - bid) / config.PIP_SIZE, 1)

        # If bot is inactive (paused), do not perform any trading actions
        if not self.state.is_active:
            logger.debug("Grid is inactive (paused). Skipping tick.")
            return

        # ── 2. Risk guards ────────────────────────────────────────────────────
        if not self.risk.is_safe_to_trade(equity, spread_pips, positions):
            self._log_status(mid, equity, positions, "⛔ RISK GUARD")
            # Send Telegram notification on new halt
            if self.risk.halted and not self._has_notified_halt:
                self._has_notified_halt = True
                from services.notification_service import notify_telegram
                await notify_telegram(f"🛑 <b>BOT HALTED</b>\n\nReason: {self.risk.halt_reason}")
            return
        else:
            self._has_notified_halt = False

        # ── 3. Sync fills (pending → filled) ─────────────────────────────────
        await self.gm.sync_fills(positions)
        await self.gm.sync_closed_positions(positions)

        # ── 4 & 5. Check profit targets and reset sides ───────────────────────
        for side in ("buy", "sell"):
            # Check for depleted side first (all levels closed)
            if self.state.is_side_depleted(side):
                logger.info(f"♻️  {side.upper()} side is fully closed/depleted. Resetting...")
                await self.gm.close_side_and_reset(
                    side          = side,
                    positions     = positions,
                    current_price = mid,
                    reason        = "Side depleted (all levels hit)",
                    equity        = equity,
                )
                positions = await self.ts.get_open_positions()
                continue

            filled = self.state.filled_levels(side)
            if not filled:
                continue

            net_pnl = self.gm.side_net_pnl(side, positions)
            logger.debug(f"  {side.upper()} net P&L: ${net_pnl:.2f}")

            # ── Trailing Profit Target Check ──────────────────────────────────
            profit_target = config.SIDE_PROFIT_TARGET_USD
            trigger_val = profit_target * (config.TRAILING_PROFIT_TRIGGER_PCT / 100.0)
            
            hwm = self.state.buy_high_water_mark if side == "buy" else self.state.sell_high_water_mark
            should_close = False
            close_reason = ""

            if net_pnl >= profit_target:
                should_close = True
                close_reason = f"Profit target hit (${net_pnl:.2f} >= ${profit_target:.2f})"
            elif net_pnl >= trigger_val:
                # Update high water mark
                if net_pnl > hwm:
                    hwm = net_pnl
                    if side == "buy":
                        self.state.buy_high_water_mark = hwm
                    else:
                        self.state.sell_high_water_mark = hwm
                    save_state(self.state)
                    logger.info(f"📈 {side.upper()} trailing profit HWM updated to ${hwm:.2f}")

                # Check for retrace from high water mark
                retrace_limit = hwm * (config.TRAILING_PROFIT_RETRACE_PCT / 100.0)
                if (hwm - net_pnl) >= retrace_limit:
                    should_close = True
                    close_reason = f"Trailing profit retrace hit (HWM: ${hwm:.2f}, P&L: ${net_pnl:.2f})"

            if should_close:
                await self.gm.close_side_and_reset(
                    side          = side,
                    positions     = positions,
                    current_price = mid,
                    reason        = close_reason,
                    equity        = equity,
                )
                # Re-fetch positions after closing so next side check is accurate
                positions = await self.ts.get_open_positions()

        # ── 6. Grid Re-anchor Drift Guard ─────────────────────────────────────
        spacing = config.GRID_SPACING_PIPS * config.PIP_SIZE
        drift_limit = config.DRIFT_REANCHOR_MULTIPLIER * spacing
        price_drift = abs(mid - self.state.anchor_price)
        
        if price_drift > drift_limit:
            logger.warning(
                f"🚨 Drift Guard triggered: Price drift |{mid:.2f} - {self.state.anchor_price:.2f}| = {price_drift:.2f} "
                f"> Limit {drift_limit:.2f} ({config.DRIFT_REANCHOR_MULTIPLIER}x spacing). Re-anchoring..."
            )
            await self.gm.re_anchor_grid(mid, equity)
            # Re-fetch positions/orders after re-anchoring to synchronize
            positions, live_orders = await asyncio.gather(
                self.ts.get_open_positions(),
                self.ts.get_pending_orders(),
            )

        # ── 7. Re-place missing orders ────────────────────────────────────────
        await self._refill_missing_orders(mid, live_orders)

        # ── 8. Save state ─────────────────────────────────────────────────────
        save_state(self.state)

        # ── 9. Status log ─────────────────────────────────────────────────────
        self._log_status(mid, equity, positions, "✅ OK")

    # ─── Re-place missing pending orders ─────────────────────────────────────

    async def _refill_missing_orders(self, current_price: float, live_orders: list) -> None:
        """
        If a pending order disappears, check if it hit TP/SL in history.
        If not in history, it was likely cancelled/rejected — re-place it.
        """
        live_ids = {o["id"] for o in live_orders}
        
        # Check if we actually have any missing orders first
        missing_levels = []
        for level in self.state.buy_levels + self.state.sell_levels:
            if level.status not in (STATUS_PENDING, STATUS_ERROR):
                continue
            if level.order_id and level.order_id in live_ids:
                continue   # Order is alive — nothing to do
            missing_levels.append(level)

        if not missing_levels:
            return

        # Fetch history once before processing missing levels
        history = await self.ts.get_history_deals()

        for level in missing_levels:
            comment = f"GRID_{level.side.upper()}_L{level.level}_C{level.cycle}"
            legacy_comment = f"GRID_{level.side.upper()}_L{level.level}"
            if any(d.get("comment") in (comment, legacy_comment) for d in history):
                logger.info(f"🎯 {level.side.upper()} L{level.level} hit TP/SL (found in history). Marking as closed.")
                level.status = STATUS_CLOSED
                continue

            logger.warning(
                f"⚠️  Missing order: {level.side.upper()} L{level.level} "
                f"@ {level.price:.2f} — re-placing..."
            )
            if level.side == "buy":
                oid = await self.ts.place_buy_limit(level.price, level.lot, level.level, level.cycle)
            else:
                oid = await self.ts.place_sell_limit(level.price, level.lot, level.level, level.cycle)

            if oid:
                level.order_id = oid
                level.status   = STATUS_PENDING
            else:
                level.status = STATUS_ERROR

    # ─── Status logging ───────────────────────────────────────────────────────

    def _log_status(self, price: float, equity: float, positions: list, tag: str) -> None:
        buy_filled  = len(self.state.filled_levels("buy"))
        sell_filled = len(self.state.filled_levels("sell"))
        open_pnl    = sum(p.get("profit", 0.0) for p in positions)
        ts          = datetime.utcnow().strftime("%H:%M:%S")

        logger.info(
            f"[{ts}] {tag} | Price {price:.2f} | Equity ${equity:,.2f} | "
            f"Open P&L ${open_pnl:+.2f} | "
            f"Fills — BUY {buy_filled}/{config.GRID_LEVELS_PER_SIDE} "
            f"SELL {sell_filled}/{config.GRID_LEVELS_PER_SIDE} | "
            f"Cycles: {self.state.total_cycles}"
        )
