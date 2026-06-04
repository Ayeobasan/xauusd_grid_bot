"""
core/grid_state.py
==================
Data structures for the grid bot's runtime state and JSON persistence.
On crash or restart, the engine reloads this file and reconciles with the broker.
"""

import json
import os
import logging
from dataclasses import dataclass, field, asdict
from typing import List, Optional

import config

logger = logging.getLogger(__name__)


# ─── Level Status Values ───────────────────────────────────────────────────────
STATUS_PENDING = "pending"   # Limit order placed, not yet filled
STATUS_FILLED  = "filled"    # Limit order filled — open position exists
STATUS_CLOSED  = "closed"    # Position has been closed (profit taken or cancelled)
STATUS_ERROR   = "error"     # Order failed to place


@dataclass
class GridLevel:
    """Represents one slot in the grid on one side (buy or sell)."""

    level:       int            # 1 = closest to anchor, 5 = furthest
    side:        str            # "buy" | "sell"
    price:       float          # The limit order trigger price
    lot:         float          # Lot size for this level (martingale-scaled)
    order_id:    Optional[str] = None   # MetaAPI pending order ID
    position_id: Optional[str] = None  # MetaAPI position ID (once filled)
    status:      str = STATUS_PENDING
    cycle:       int = 0


@dataclass
class GridState:
    """Complete runtime state of the symmetric grid bot."""

    buy_levels:          List[GridLevel] = field(default_factory=list)
    sell_levels:         List[GridLevel] = field(default_factory=list)
    anchor_price:        float = 0.0    # Mid-price when grid was last initialised
    daily_start_balance: float = 0.0   # Balance at start of current trading day
    total_cycles:        int   = 0      # Total number of grid resets (profit cycles)
    is_active:           bool  = False  # Whether a live grid is currently deployed
    schema_version:      int   = 2
    consecutive_losses:  int   = 0
    buy_high_water_mark:  float = 0.0
    sell_high_water_mark: float = 0.0

    # ── Serialisation ─────────────────────────────────────────────────────────

    def to_dict(self) -> dict:
        return {
            "buy_levels":          [asdict(l) for l in self.buy_levels],
            "sell_levels":         [asdict(l) for l in self.sell_levels],
            "anchor_price":        self.anchor_price,
            "daily_start_balance": self.daily_start_balance,
            "total_cycles":        self.total_cycles,
            "is_active":           self.is_active,
            "schema_version":      self.schema_version,
            "consecutive_losses":  self.consecutive_losses,
            "buy_high_water_mark":  self.buy_high_water_mark,
            "sell_high_water_mark": self.sell_high_water_mark,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "GridState":
        obj = cls()
        version = data.get("schema_version", 1)
        
        buy_levels = []
        for lv in data.get("buy_levels", []):
            buy_levels.append(
                GridLevel(
                    level       = lv.get("level"),
                    side        = lv.get("side"),
                    price       = lv.get("price"),
                    lot         = lv.get("lot"),
                    order_id    = lv.get("order_id"),
                    position_id = lv.get("position_id"),
                    status      = lv.get("status", STATUS_PENDING),
                    cycle       = lv.get("cycle", 0),
                )
            )
        obj.buy_levels = buy_levels

        sell_levels = []
        for lv in data.get("sell_levels", []):
            sell_levels.append(
                GridLevel(
                    level       = lv.get("level"),
                    side        = lv.get("side"),
                    price       = lv.get("price"),
                    lot         = lv.get("lot"),
                    order_id    = lv.get("order_id"),
                    position_id = lv.get("position_id"),
                    status      = lv.get("status", STATUS_PENDING),
                    cycle       = lv.get("cycle", 0),
                )
            )
        obj.sell_levels = sell_levels

        obj.anchor_price         = data.get("anchor_price", 0.0)
        obj.daily_start_balance  = data.get("daily_start_balance", 0.0)
        obj.total_cycles         = data.get("total_cycles", 0)
        obj.is_active            = data.get("is_active", False)
        obj.schema_version       = data.get("schema_version", 2)
        obj.consecutive_losses   = data.get("consecutive_losses", 0)
        obj.buy_high_water_mark  = data.get("buy_high_water_mark", 0.0)
        obj.sell_high_water_mark = data.get("sell_high_water_mark", 0.0)

        # Migration logic if version == 1
        if version == 1:
            logger.info("Migrating state file from version 1 to version 2.")
            obj.schema_version = 2
            obj.consecutive_losses = 0
            obj.buy_high_water_mark = 0.0
            obj.sell_high_water_mark = 0.0
            for lvl in obj.buy_levels + obj.sell_levels:
                lvl.cycle = 0

        return obj

    # ── Convenience helpers ───────────────────────────────────────────────────

    def levels_by_side(self, side: str) -> List[GridLevel]:
        return self.buy_levels if side == "buy" else self.sell_levels

    def filled_levels(self, side: str) -> List[GridLevel]:
        return [lv for lv in self.levels_by_side(side) if lv.status == STATUS_FILLED]

    def pending_levels(self, side: str) -> List[GridLevel]:
        return [lv for lv in self.levels_by_side(side) if lv.status == STATUS_PENDING]

    def is_side_depleted(self, side: str) -> bool:
        """
        Returns True if all levels on a side are either CLOSED or in ERROR.
        This means no active positions OR pending orders exist for this side.
        """
        levels = self.levels_by_side(side)
        if not levels:
            return True
        return all(lv.status in (STATUS_CLOSED, STATUS_ERROR) for lv in levels)


# ─── Persistence Helpers ──────────────────────────────────────────────────────

def save_state(state: GridState) -> None:
    """Write state to disk atomically (write to .tmp then rename)."""
    tmp = config.STATE_FILE + ".tmp"
    try:
        with open(tmp, "w") as f:
            json.dump(state.to_dict(), f, indent=2)
        os.replace(tmp, config.STATE_FILE)
    except Exception as exc:
        logger.error(f"Failed to save state: {exc}")


def load_state() -> GridState:
    """Load state from disk, or return a blank state if none exists."""
    if not os.path.exists(config.STATE_FILE):
        logger.info("No state file found — starting with clean state.")
        return GridState()
    try:
        with open(config.STATE_FILE, "r") as f:
            data = json.load(f)
        logger.info(f"📂 Loaded grid state from {config.STATE_FILE}")
        return GridState.from_dict(data)
    except Exception as exc:
        logger.warning(f"Could not parse state file ({exc}) — starting clean.")
        return GridState()
