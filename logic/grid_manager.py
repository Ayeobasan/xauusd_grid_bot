"""
logic/grid_manager.py
======================
The heart of the grid bot.

Responsibilities
----------------
* Calculate martingale lot sizes for each level.
* Calculate buy/sell limit prices from an anchor.
* Place the initial grid (both sides) via TradingService.
* Sync live fill state: detect when limit orders become positions.
* Reconcile state on restart against broker's actual open positions/orders.
* Calculate per-side net P&L across all filled positions.
* Close a profitable side and re-deploy that side's grid from the current price.
"""

import logging
import csv
import os
from datetime import datetime
from typing import List

from core.grid_state import (
    GridLevel, GridState,
    STATUS_PENDING, STATUS_FILLED, STATUS_CLOSED, STATUS_ERROR,
    save_state,
)
from services.trading_service import TradingService
import config

logger = logging.getLogger(__name__)


# ─── Pure calculation helpers ─────────────────────────────────────────────────

def lot_for_level(level: int, base_lot: float) -> float:
    """
    Martingale lot size for a given grid level (1-indexed).
    level=1 → base_lot
    level=2 → base_lot × MARTINGALE_MULT
    level=3 → base_lot × MARTINGALE_MULT²
    …and so on, rounded to LOT_DECIMALS decimal places.
    """
    raw = base_lot * (config.MARTINGALE_MULT ** (level - 1))
    return round(raw, config.LOT_DECIMALS)


def grid_prices(anchor: float, side: str) -> List[float]:
    """
    Return the list of limit prices for all levels on one side.

    Buy  side: prices descend from anchor  (L1 is closest below)
    Sell side: prices ascend  from anchor  (L1 is closest above)
    """
    spacing = config.GRID_SPACING_PIPS * config.PIP_SIZE
    direction = -1 if side == "buy" else +1
    return [
        round(anchor + direction * spacing * i, 2)
        for i in range(1, config.GRID_LEVELS_PER_SIDE + 1)
    ]


# ─── GridManager ─────────────────────────────────────────────────────────────

class GridManager:
    """Orchestrates the full lifecycle of the symmetric XAUUSD grid."""

    def __init__(self, ts: TradingService, state: GridState):
        self.ts    = ts
        self.state = state

    def _calculate_base_lot(self, equity: float) -> float:
        """Calculate dynamic base lot size based on account equity, or fallback to config."""
        if config.USE_DYNAMIC_LOT_SIZING and equity > 0:
            max_grid_pips = config.GRID_LEVELS_PER_SIDE * config.GRID_SPACING_PIPS
            calculated = (equity * (config.RISK_PCT_PER_LEVEL / 100.0)) / (max_grid_pips * config.PIP_VALUE_USD)
            base_lot = max(0.01, round(calculated, config.LOT_DECIMALS))
            logger.info(f"⚖️ Calculated dynamic base lot: {base_lot} (Equity: ${equity:,.2f}, Risk: {config.RISK_PCT_PER_LEVEL}%)")
            return base_lot
        else:
            return config.BASE_LOT

    # ── Initialisation ────────────────────────────────────────────────────────

    async def initialize_grid(self, anchor: float, balance: float, equity: float) -> None:
        """
        Deploy a fresh symmetric grid centred on *anchor*.
        Clears any existing level lists and places all orders from scratch.
        """
        logger.info(f"🔧 Initialising grid | Anchor: {anchor:.2f}")
        self.state.anchor_price        = anchor
        self.state.daily_start_balance = balance
        self.state.is_active           = True
        self.state.buy_levels.clear()
        self.state.sell_levels.clear()
        self.state.consecutive_losses   = 0

        base_lot = self._calculate_base_lot(equity)

        await self._deploy_side("buy",  anchor, base_lot)
        await self._deploy_side("sell", anchor, base_lot)

        save_state(self.state)
        logger.info("✅ Grid initialised. Levels summary:")
        self._log_grid_summary()

    async def _deploy_side(self, side: str, anchor: float, base_lot: float) -> None:
        """Place all limit orders for one side and record the levels in state."""
        prices    = grid_prices(anchor, side)
        container = self.state.buy_levels if side == "buy" else self.state.sell_levels
        container.clear()
        cycle = self.state.total_cycles

        for idx, price in enumerate(prices):
            lvl_num = idx + 1
            lot     = lot_for_level(lvl_num, base_lot)

            if side == "buy":
                oid = await self.ts.place_buy_limit(price, lot, lvl_num, cycle)
            else:
                oid = await self.ts.place_sell_limit(price, lot, lvl_num, cycle)

            container.append(
                GridLevel(
                    level    = lvl_num,
                    side     = side,
                    price    = price,
                    lot      = lot,
                    order_id = oid,
                    status   = STATUS_PENDING if oid else STATUS_ERROR,
                    cycle    = cycle,
                )
            )

    # ── Broker reconciliation on restart ──────────────────────────────────────

    async def reconcile_with_broker(self) -> None:
        """
        Called at startup when an existing state file is found.
        Compares local level records against the broker's live positions and
        pending orders, correcting any status mismatches caused by crashes or
        connection drops.
        """
        logger.info("🔄 Reconciling local state with broker...")

        positions = await self.ts.get_open_positions()
        orders    = await self.ts.get_pending_orders()

        live_pos_ids   = {p["id"]  for p in positions}
        live_order_ids = {o["id"]  for o in orders}

        # Build comment → position_id lookup for matching by order comment
        comment_to_pos = {
            p.get("comment", ""): p["id"]
            for p in positions
        }

        for level in self.state.buy_levels + self.state.sell_levels:

            if level.status == STATUS_PENDING:
                if level.order_id in live_order_ids:
                    pass  # Still pending — no change needed
                else:
                    # Order disappeared: check if it filled into a position
                    comment = f"GRID_{level.side.upper()}_L{level.level}_C{level.cycle}"
                    legacy_comment = f"GRID_{level.side.upper()}_L{level.level}"
                    found_pos_id = comment_to_pos.get(comment) or comment_to_pos.get(legacy_comment)

                    if found_pos_id:
                        level.status      = STATUS_FILLED
                        level.position_id = found_pos_id
                        logger.info(f"♻️  {level.side} L{level.level}: order filled → pos {level.position_id}")
                    else:
                        # Order disappeared and not an open position.
                        # Check if it hit TP/SL (exists in history)
                        history = await self.ts.get_history_deals()
                        
                        # Look for a deal with this comment
                        if any(d.get("comment") in (comment, legacy_comment) for d in history):
                            level.status = STATUS_CLOSED
                            logger.info(f"♻️  {level.side} L{level.level}: found in history (hit TP/SL) — staying closed")
                        else:
                            # Order is gone and no history found: mark for re-placement
                            level.order_id = None
                            level.status   = STATUS_PENDING
                            logger.info(f"♻️  {level.side} L{level.level}: order missing — marked for re-placement")

            elif level.status == STATUS_FILLED:
                if level.position_id not in live_pos_ids:
                    level.status = STATUS_CLOSED
                    logger.info(f"♻️  {level.side} L{level.level}: position already closed at broker")

        save_state(self.state)
        logger.info("✅ Reconciliation complete.")

    async def sync_closed_positions(self, live_positions: list) -> None:
        """
        Detect if a previously FILLED level is no longer an open position.
        This happens when the position hits TP/SL or is closed manually.
        """
        live_pos_ids = {p["id"] for p in live_positions}
        for level in self.state.buy_levels + self.state.sell_levels:
            if level.status == STATUS_FILLED and level.position_id:
                if level.position_id not in live_pos_ids:
                    level.status = STATUS_CLOSED
                    logger.info(f"🎯 {level.side.upper()} L{level.level}: position closed (hit TP/SL or manual)")

    async def sync_fills(self, positions: list) -> None:
        """
        Update level statuses when the broker has filled a previously-pending
        limit order (turning it into an open position).
        """
        # Map comment string → position_id for O(1) lookup
        comment_to_pid = {p.get("comment", ""): p["id"] for p in positions}

        for level in self.state.buy_levels + self.state.sell_levels:
            if level.status != STATUS_PENDING:
                continue

            comment = f"GRID_{level.side.upper()}_L{level.level}_C{level.cycle}"
            legacy_comment = f"GRID_{level.side.upper()}_L{level.level}"
            found_pid = comment_to_pid.get(comment) or comment_to_pid.get(legacy_comment)

            if found_pid:
                level.status      = STATUS_FILLED
                level.position_id = found_pid
                logger.info(
                    f"🔔 FILL | {level.side.upper()} L{level.level} "
                    f"@ {level.price:.2f} | Lot {level.lot} | Pos {level.position_id}"
                )

    # ── P&L calculation ───────────────────────────────────────────────────────

    def side_net_pnl(self, side: str, positions: list) -> float:
        """
        Sum of unrealised profit + swap for all filled positions on one side.
        Returns a USD float (negative = losing, positive = profitable).
        """
        filled_pos_ids = {
            lv.position_id
            for lv in self.state.filled_levels(side)
            if lv.position_id
        }
        total = sum(
            p.get("profit", 0.0) + p.get("swap", 0.0)
            for p in positions
            if p["id"] in filled_pos_ids
        )
        return round(total, 2)

    # ── Close and reset a profitable side ────────────────────────────────────

    async def close_side_and_reset(
        self,
        side: str,
        positions: list,
        current_price: float,
        reason: str = "Profit target hit",
        equity: float = 0.0,
    ) -> None:
        """
        1. Record the trade in the journal CSV.
        2. Close all filled positions on *side*.
        3. Cancel all pending limit orders on *side*.
        4. Check and track consecutive losses. If the consecutive loss limit is breached,
           trigger a pause (cancel all pending orders and close all filled positions on BOTH sides, set is_active=False).
        5. If not paused, re-deploy that side's grid anchored to *current_price*.
        6. Increment the cycle counter and save state.
        """
        logger.info(
            f"🔄 {side.upper()} grid reset triggered | Reason: {reason} | "
            f"Cleaning up side..."
        )

        levels = self.state.levels_by_side(side)

        # ── Step 1: Record trade in journal CSV before closing ────────────────
        # Get levels filled (how many levels had STATUS_FILLED before closing)
        levels_filled = sum(1 for lv in levels if lv.status == STATUS_FILLED)
        
        # Calculate net P&L before closing
        net_pnl = self.side_net_pnl(side, positions)

        # Write to trade_journal.csv
        journal_file = "trade_journal.csv"
        file_exists = os.path.exists(journal_file)
        
        try:
            with open(journal_file, "a", newline="", encoding="utf-8") as f:
                writer = csv.writer(f)
                if not file_exists:
                    writer.writerow(["timestamp", "side", "net_pnl", "levels_filled", "anchor", "cycle_number"])
                writer.writerow([
                    datetime.utcnow().isoformat(),
                    side,
                    net_pnl,
                    levels_filled,
                    self.state.anchor_price,
                    self.state.total_cycles + 1
                ])
            logger.info(f"📝 Trade recorded in journal: {side.upper()} | P&L: ${net_pnl:+.2f} | Levels Filled: {levels_filled} | Cycle: {self.state.total_cycles + 1}")
        except Exception as e:
            logger.error(f"Error writing to trade journal CSV: {e}")

        # ── Step 2: Close filled positions ───────────────────────────────────
        for lv in levels:
            if lv.status == STATUS_FILLED and lv.position_id:
                success = await self.ts.close_position(lv.position_id)
                if success:
                    lv.status = STATUS_CLOSED

        # ── Step 3: Cancel remaining pending orders ───────────────────────────
        for lv in levels:
            if lv.status == STATUS_PENDING and lv.order_id:
                await self.ts.cancel_order(lv.order_id)
                lv.status = STATUS_CLOSED

        # ── Step 4: Track consecutive losses ──────────────────────────────────
        is_loss = (reason == "Side depleted (all levels hit)")
        if is_loss:
            self.state.consecutive_losses += 1
            logger.warning(f"⚠️ {side.upper()} side depleted. Consecutive losses: {self.state.consecutive_losses}")
        else:
            self.state.consecutive_losses = 0

        # Check consecutive loss threshold
        if self.state.consecutive_losses >= config.MAX_CONSECUTIVE_LOSSES:
            logger.critical(
                f"🛑 Max consecutive losses reached ({self.state.consecutive_losses} >= {config.MAX_CONSECUTIVE_LOSSES}). "
                f"Triggering consecutive-loss pause!"
            )
            # Cancel pending orders on both sides
            for s in ("buy", "sell"):
                for lv in self.state.levels_by_side(s):
                    if lv.status == STATUS_PENDING and lv.order_id:
                        await self.ts.cancel_order(lv.order_id)
                        lv.status = STATUS_CLOSED

            # Close filled positions on both sides (Fix #5)
            for s in ("buy", "sell"):
                for lv in self.state.levels_by_side(s):
                    if lv.status == STATUS_FILLED and lv.position_id:
                        success = await self.ts.close_position(lv.position_id)
                        if success:
                            lv.status = STATUS_CLOSED
            
            self.state.is_active = False
            save_state(self.state)
            
            # Send Telegram Alert
            from services.notification_service import notify_telegram
            await notify_telegram(
                f"⏸️ <b>BOT PAUSED (CONSECUTIVE LOSSES)</b>\n\n"
                f"Consecutive losses: {self.state.consecutive_losses} / {config.MAX_CONSECUTIVE_LOSSES}\n"
                f"Grid has been fully closed and pending orders cancelled."
            )
            return

        # ── Step 5: Re-deploy this side from current price ────────────────────
        self.state.total_cycles += 1
        
        # Reset trailing profit high water mark for this side
        if side == "buy":
            self.state.buy_high_water_mark = 0.0
        else:
            self.state.sell_high_water_mark = 0.0

        base_lot = self._calculate_base_lot(equity)
        await self._deploy_side(side, current_price, base_lot)

        save_state(self.state)
        logger.info(
            f"🔁 {side.upper()} grid reset | "
            f"Cycle #{self.state.total_cycles} | "
            f"New anchor: {current_price:.2f}"
        )

    # ── Grid re-anchor logic ─────────────────────────────────────────────────

    async def re_anchor_grid(self, new_anchor: float, equity: float) -> None:
        """
        Re-anchor the grid to the new anchor price.
        1. Cancel all pending orders on both sides.
        2. Update anchor price.
        3. For each side, calculate new grid prices.
        4. For any level that is not FILLED, update its price to the new grid price
           and place a new limit order.
        """
        logger.info(f"🚨 Re-anchoring grid to new anchor: {new_anchor:.2f}")
        self.state.anchor_price = new_anchor
        cycle = self.state.total_cycles
        base_lot = self._calculate_base_lot(equity)

        for side in ("buy", "sell"):
            levels = self.state.buy_levels if side == "buy" else self.state.sell_levels
            new_prices = grid_prices(new_anchor, side)

            # Cancel all pending orders for this side first
            for lv in levels:
                if lv.status == STATUS_PENDING and lv.order_id:
                    await self.ts.cancel_order(lv.order_id)
                    lv.order_id = None

            # Re-place pending orders at new prices
            for idx, lv in enumerate(levels):
                if lv.status == STATUS_FILLED:
                    # Keep filled position untouched
                    continue

                new_price = new_prices[idx]
                lot = lot_for_level(lv.level, base_lot)
                
                if side == "buy":
                    oid = await self.ts.place_buy_limit(new_price, lot, lv.level, cycle)
                else:
                    oid = await self.ts.place_sell_limit(new_price, lot, lv.level, cycle)

                lv.price = new_price
                lv.order_id = oid
                lv.status = STATUS_PENDING if oid else STATUS_ERROR
                lv.cycle = cycle

        save_state(self.state)
        logger.info("✅ Re-anchoring complete.")
        self._log_grid_summary()

    # ── Diagnostics ───────────────────────────────────────────────────────────

    def _log_grid_summary(self) -> None:
        for side in ("buy", "sell"):
            levels = self.state.levels_by_side(side)
            rows   = " | ".join(
                f"L{lv.level}@{lv.price:.2f}={lv.lot}"
                for lv in levels
            )
            logger.info(f"  {side.upper()}: {rows}")
