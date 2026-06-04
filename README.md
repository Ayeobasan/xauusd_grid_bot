# XAUUSD Symmetric Martingale Grid Bot

> **Institutional-grade algorithmic trading system** built on MetaAPI Cloud, targeting
> XAUUSD (Gold/USD) with a symmetric martingale grid strategy and full risk governance.

---

## Table of Contents

1. [Strategy Overview](#strategy-overview)
2. [Architecture](#architecture)
3. [Grid Mechanics](#grid-mechanics)
4. [Risk Management](#risk-management)
5. [Fault Tolerance](#fault-tolerance)
6. [Quick Start](#quick-start)
7. [Configuration Reference](#configuration-reference)
8. [File Structure](#file-structure)

---

## Strategy Overview

The bot deploys a **symmetric, two-sided grid** of pending limit orders above and below
the current XAUUSD price at bot startup. As price moves, grid levels fill and accumulate
open positions on one or both sides.

**Core profit mechanism:**
When the combined unrealised P&L of all positions on one side (buy *or* sell) reaches a
configurable profit target, that entire side is **closed in full** and a fresh grid is
re-deployed from the current market price. The opposite side continues running
independently.

This design ensures the bot generates **recurring, independent profit cycles** on each
side without waiting for the full grid to reset.

---

## Architecture

```
xauusd_grid_bot/
│
├── main.py                     # Entry point — bootstraps and runs the engine
├── config.py                   # All runtime parameters (single source of truth)
├── requirements.txt
├── .env.example                # Credential template
│
├── core/
│   ├── engine.py               # Main async execution loop (tick orchestrator)
│   ├── grid_state.py           # GridState / GridLevel dataclasses + JSON persistence
│   └── logger.py               # Rotating file + coloured console logging
│
├── logic/
│   └── grid_manager.py         # Grid pricing, placement, P&L, fill sync, reset logic
│
├── management/
│   └── risk_manager.py         # Daily loss limit, spread guard, exposure cap
│
└── services/
    └── trading_service.py      # MetaAPI SDK wrapper (connection, orders, positions)
```

**Design principles:**
- **Single-responsibility** — each module has one job. Swapping the broker SDK only
  requires editing `trading_service.py`.
- **Async-first** — the entire stack is `asyncio`-native for non-blocking I/O.
- **State-first** — every mutation is persisted to `state.json` before the next tick,
  enabling crash recovery with zero trade loss.

---

## Grid Mechanics

### Initial Deployment

On first start (or after a full grid reset), the bot:
1. Reads the current XAUUSD mid-price as the **anchor**.
2. Places **5 BUY LIMIT** orders below the anchor, spaced 50 pips ($5.00) apart.
3. Places **5 SELL LIMIT** orders above the anchor, spaced 50 pips apart.

```
  SELL L5  ──  anchor + $25.00   Lot: 0.05
  SELL L4  ──  anchor + $20.00   Lot: 0.03
  SELL L3  ──  anchor + $15.00   Lot: 0.02
  SELL L2  ──  anchor + $10.00   Lot: 0.02
  SELL L1  ──  anchor +  $5.00   Lot: 0.01
  ─────────── ANCHOR PRICE ──────────────
  BUY  L1  ──  anchor -  $5.00   Lot: 0.01
  BUY  L2  ──  anchor - $10.00   Lot: 0.02
  BUY  L3  ──  anchor - $15.00   Lot: 0.02
  BUY  L4  ──  anchor - $20.00   Lot: 0.03
  BUY  L5  ──  anchor - $25.00   Lot: 0.05
```

### Martingale Lot Schedule

Each deeper grid level uses a larger position size (×1.5 multiplier), so that when the
profitable side closes, the heavier positions pulled back to profit cover all the earlier
lighter losses:

| Level | Formula          | Lot Size |
|-------|-----------------|----------|
| L1    | 0.01 × 1.5⁰    | 0.01     |
| L2    | 0.01 × 1.5¹    | 0.02     |
| L3    | 0.01 × 1.5²    | 0.02     |
| L4    | 0.01 × 1.5³    | 0.03     |
| L5    | 0.01 × 1.5⁴    | 0.05     |

### Profit Cycle

Each tick, the engine evaluates:

```
side_net_pnl = Σ (unrealised_profit + swap) for all FILLED positions on that side
```

When `side_net_pnl ≥ SIDE_PROFIT_TARGET_USD`:
1. All open positions on that side are **closed at market**.
2. All remaining pending orders on that side are **cancelled**.
3. A fresh 5-level grid is deployed on that side from the **current price**.
4. The cycle counter increments. The opposite side is untouched.

---

## Risk Management

Three independent guards run at the start of every tick:

| Guard | Trigger | Action |
|---|---|---|
| **Daily Loss Limit** | Equity drawdown ≥ 10% of day-start balance | **HALT** — bot stops entirely, positions held |
| **Spread Guard** | Live spread > 30 pips | **SKIP** current tick only, resume next tick |
| **Exposure Cap** | Total gross open value > $50,000 | **SKIP** current tick only |

Guards are configured in `config.py` and can be tuned independently.

---

## Fault Tolerance

### State Persistence
Every state change is written to `state.json` atomically (write-then-rename) before the
next tick runs. On crash or deliberate restart, state is reloaded from disk.

### Startup Reconciliation
If a state file is found at startup, the bot runs a full reconciliation pass:
- Compares each local `GridLevel` record against the broker's live positions and orders.
- Detects fills that happened while the bot was offline.
- Marks positions that were closed externally.
- Ensures no duplicate orders are placed.

### Order Retry
Every limit order placement retries up to 3 times with a 2-second delay before marking
the level as `ERROR`. Missing orders are detected each tick and automatically re-placed.

### Asyncio Lock
A single `asyncio.Lock` wraps the entire tick, preventing concurrent execution if a tick
takes longer than `LOOP_INTERVAL_SECONDS`.

---

## Quick Start

### Prerequisites
- Python 3.10+
- MetaAPI Cloud account with an MT5 broker account connected
- XAUUSD available on your broker

### Installation

```bash
# 1. Clone and enter the project
git clone <your-repo-url>
cd xauusd_grid_bot

# 2. Create a virtual environment
python -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate

# 3. Install dependencies
pip install -r requirements.txt

# 4. Configure credentials
cp .env.example .env
# Edit .env and fill in META_API_TOKEN and ACCOUNT_ID

# 5. Review and adjust strategy parameters
nano config.py

# 6. Run the bot
python main.py                  # Production (INFO logging)
python main.py --debug          # Verbose (DEBUG logging)
```

### Stopping the Bot
Press `Ctrl+C`. The bot disconnects cleanly and saves state. All open positions remain
live at the broker — nothing is force-closed on shutdown.

---

## Configuration Reference

All parameters live in `config.py`:

| Parameter | Default | Description |
|---|---|---|
| `GRID_SPACING_PIPS` | 50 | Distance between grid levels in pips |
| `GRID_LEVELS_PER_SIDE` | 5 | Max levels per side (buy + sell = 10 total) |
| `BASE_LOT` | 0.01 | Lot size for Level 1 (closest to anchor) |
| `MARTINGALE_MULT` | 1.5 | Lot size multiplier per deeper level |
| `SIDE_PROFIT_TARGET_USD` | $10.00 | Net P&L to trigger a side close & reset |
| `DAILY_LOSS_LIMIT_PCT` | 10% | Daily equity drawdown halt threshold |
| `MAX_SPREAD_PIPS` | 30 | Maximum allowed spread before skipping a tick |
| `MAX_TOTAL_EXPOSURE_USD` | $50,000 | Hard cap on total open position gross value |
| `LOOP_INTERVAL_SECONDS` | 5 | Polling frequency in seconds |

---

## File Structure

```
state.json          — Live grid state (auto-managed, do not edit manually)
grid_bot.log        — Rotating log file (10 MB × 5 backups)
.env                — Your credentials (never commit this)
```

---

*Built with Python 3.10+ · MetaAPI Cloud SDK · asyncio*
