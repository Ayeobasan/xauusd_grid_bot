"""
management/risk_manager.py
===========================
Runtime risk enforcement layer.

Guards applied every tick (before any grid logic runs):
  1. Daily loss limit — halts the bot if equity drops too far.
  2. Spread guard    — skips cycles when the broker widens spreads (news events).
  3. Exposure cap    — prevents total open value from exceeding a hard ceiling.

When any guard triggers a halt, the bot stops opening new grid levels.
Existing positions remain open (they are managed by the grid reset logic).
"""

import logging
import config

logger = logging.getLogger(__name__)


class RiskManager:

    def __init__(self):
        self._daily_start_balance: float = 0.0
        self.halted:               bool  = False
        self.halt_reason:          str   = ""

    # ─── Balance calibration ─────────────────────────────────────────────────

    def set_daily_start_balance(self, balance: float) -> None:
        """Called once at midnight (or bot start) with the account balance."""
        self._daily_start_balance = balance
        logger.info(f"📅 Daily start balance set: ${balance:,.2f}")

    # ─── Individual guards ────────────────────────────────────────────────────

    def _check_daily_loss(self, equity: float) -> bool:
        """
        Returns False and halts the bot if the daily equity drawdown
        has exceeded DAILY_LOSS_LIMIT_PCT of the starting balance.
        """
        if self._daily_start_balance <= 0:
            return True                    # Cannot evaluate — pass through

        loss_pct = (
            (self._daily_start_balance - equity) / self._daily_start_balance
        ) * 100

        if loss_pct >= config.DAILY_LOSS_LIMIT_PCT:
            reason = (
                f"Daily loss limit breached: "
                f"{loss_pct:.2f}% ≥ {config.DAILY_LOSS_LIMIT_PCT}% "
                f"(Equity ${equity:,.2f} vs start ${self._daily_start_balance:,.2f})"
            )
            self._halt(reason)
            return False

        remaining = config.DAILY_LOSS_LIMIT_PCT - loss_pct
        logger.debug(f"Daily loss: {loss_pct:.2f}% | Buffer remaining: {remaining:.2f}%")
        return True

    def _check_emergency_equity(self, equity: float) -> bool:
        """
        Returns False and halts the bot if the current equity drops below
        EMERGENCY_EQUITY_STOP_PCT % of the starting balance.
        """
        if self._daily_start_balance <= 0:
            return True

        emergency_limit = self._daily_start_balance * (config.EMERGENCY_EQUITY_STOP_PCT / 100.0)
        if equity <= emergency_limit:
            reason = (
                f"Emergency Equity Stop breached: "
                f"Equity ${equity:,.2f} <= Emergency Limit ${emergency_limit:,.2f} "
                f"({config.EMERGENCY_EQUITY_STOP_PCT}% of starting balance ${self._daily_start_balance:,.2f})"
            )
            self._halt(reason)
            return False

        return True

    def _check_spread(self, spread_pips: float) -> bool:
        """Returns False (skip cycle, no halt) if spread is too wide."""
        if spread_pips > config.MAX_SPREAD_PIPS:
            logger.warning(
                f"⚠️  Spread guard: {spread_pips:.1f} pips > "
                f"{config.MAX_SPREAD_PIPS} pip limit. Skipping cycle."
            )
            return False
        return True

    def _check_exposure(self, positions: list) -> bool:
        """
        Returns False (skip cycle, no halt) if total gross open value
        exceeds MAX_TOTAL_EXPOSURE_USD.
        """
        gross = sum(
            p.get("volume", 0.0) * p.get("openPrice", 0.0)
            for p in positions
        )
        if gross > config.MAX_TOTAL_EXPOSURE_USD:
            logger.warning(
                f"⚠️  Exposure cap: ${gross:,.0f} > "
                f"${config.MAX_TOTAL_EXPOSURE_USD:,.0f}. Skipping cycle."
            )
            return False
        return True

    # ─── Composite check (called every tick) ─────────────────────────────────

    def is_safe_to_trade(
        self,
        equity:      float,
        spread_pips: float,
        positions:   list,
    ) -> bool:
        """
        Master safety gate.  Returns True only when ALL guards pass.
        Call this at the start of every tick before any grid logic.
        """
        if self.halted:
            logger.critical(f"🛑 Bot halted — {self.halt_reason}")
            return False

        if not self._check_daily_loss(equity):
            return False                  # _check_daily_loss already halted

        if not self._check_emergency_equity(equity):
            return False                  # _check_emergency_equity already halted

        if not self._check_spread(spread_pips):
            return False                  # Skip this tick, not a halt

        if not self._check_exposure(positions):
            return False                  # Skip this tick, not a halt

        return True

    # ─── Halt helper ─────────────────────────────────────────────────────────

    def _halt(self, reason: str) -> None:
        self.halted      = True
        self.halt_reason = reason
        logger.critical(f"🛑 BOT HALTED — {reason}")

    def reset_halt(self) -> None:
        """Manual override to resume after operator review."""
        self.halted      = False
        self.halt_reason = ""
        logger.info("✅ Risk halt cleared manually.")
