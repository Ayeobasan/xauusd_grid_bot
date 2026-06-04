"""
XAUUSD Symmetric Grid Bot — Configuration
==========================================
All runtime parameters live here. Adjust before deployment.
"""

import os
from dotenv import load_dotenv

load_dotenv()

# ─── MetaAPI Credentials ───────────────────────────────────────────────────────
META_API_TOKEN: str = os.getenv("META_API_TOKEN", "YOUR_TOKEN_HERE")
ACCOUNT_ID:     str = os.getenv("ACCOUNT_ID",     "YOUR_ACCOUNT_ID_HERE")

# ─── Symbol ───────────────────────────────────────────────────────────────────
SYMBOL:         str = "XAUUSD"
MAGIC_NUMBER:   int = 202401     # Unique fingerprint for this bot's orders

# ─── Grid Parameters ──────────────────────────────────────────────────────────
# XAUUSD pip conventions on MT5:
#   Price is quoted to 2 decimal places (e.g., 2350.25)
#   1 pip = $0.10 in price movement
#   50 pips = $5.00 spacing between grid levels
GRID_SPACING_PIPS:    int   = 50      # Distance between each grid level
PIP_SIZE:             float = 0.10    # 1 pip = $0.10 for XAUUSD
GRID_LEVELS_PER_SIDE: int   = 5       # Maximum levels on each side (buy + sell)
BASE_LOT:             float = 0.01    # Level 1 (closest) lot size
MARTINGALE_MULT:      float = 1.5     # Each deeper level: lot × this multiplier
LOT_DECIMALS:         int   = 2       # Round lots to this many decimal places

# Computed martingale schedule (for reference, auto-calculated in code):
#   L1 = 0.01 | L2 = 0.02 | L3 = 0.02 | L4 = 0.03 | L5 = 0.05

# ─── Profit / Closing ─────────────────────────────────────────────────────────
# When total unrealized P&L for one side (all filled positions) hits this
# threshold, all positions on that side are closed and the grid resets.
SIDE_PROFIT_TARGET_USD: float = 10.0
HARD_TP_PIPS:           int   = 0       # Optional broker-side TP (0 to disable)
HARD_SL_PIPS:           int   = 500     # Optional broker-side SL (0 to disable)

# ─── Trailing Profit Target ───────────────────────────────────────────────────
TRAILING_PROFIT_TRIGGER_PCT: float = 80.0    # Start trailing once P&L reaches 80% of target
TRAILING_PROFIT_RETRACE_PCT: float = 20.0    # Close if P&L retraces by 20% from high water mark

# ─── Grid Re-anchor Drift Guard ───────────────────────────────────────────────
DRIFT_REANCHOR_MULTIPLIER:   float = 3.0     # Re-anchor if price drifts by N x spacing

# ─── Risk Guards ──────────────────────────────────────────────────────────────
DAILY_LOSS_LIMIT_PCT:      float = 10.0    # Halt if daily equity loss > 10%
EMERGENCY_EQUITY_STOP_PCT: float = 50.0    # Halt if equity drops below 50% of starting balance
MAX_SPREAD_PIPS:           float = 30.0    # Skip cycle if spread exceeds this
MAX_TOTAL_EXPOSURE_USD:    float = 50_000  # Hard cap on gross open position value
MAX_CONSECUTIVE_LOSSES:    int   = 3       # Pause bot if consecutive losses hit this

# ─── Dynamic Lot Sizing ───────────────────────────────────────────────────────
USE_DYNAMIC_LOT_SIZING: bool  = True    # Enable dynamic lot sizing based on equity
RISK_PCT_PER_LEVEL:     float = 1.0     # Percentage of equity to risk per level
PIP_VALUE_USD:          float = 10.0    # USD value of 1 pip for 1 standard lot of XAUUSD

# ─── Telegram Alerts ──────────────────────────────────────────────────────────
TELEGRAM_BOT_TOKEN: str = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID:   str = os.getenv("TELEGRAM_CHAT_ID", "")

# ─── Execution ────────────────────────────────────────────────────────────────
LOOP_INTERVAL_SECONDS: int   = 5        # Main loop polling frequency
ORDER_RETRY_ATTEMPTS:  int   = 3        # Retries per order placement
ORDER_RETRY_DELAY_SEC: float = 2.0      # Delay between retries
STATE_FILE:            str   = "state.json"
LOG_FILE:              str   = "grid_bot.log"
