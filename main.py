"""
main.py
=======
Entry point for the XAUUSD Symmetric Martingale Grid Bot.

Usage
-----
  python main.py           # Production mode (INFO logging)
  python main.py --debug   # Verbose mode (DEBUG logging, tick-by-tick output)
"""

import asyncio
import argparse
import sys
import os
import ssl
import certifi

# macOS SSL Certificate Patch
# This ensures that Python can find the correct certificate bundle on macOS.
os.environ["SSL_CERT_FILE"] = certifi.where()
os.environ["REQUESTS_CA_BUNDLE"] = certifi.where()
ssl_context = ssl.create_default_context(cafile=certifi.where())

from core.logger import setup_logging
from core.engine import GridEngine


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="XAUUSD Symmetric Grid Bot")
    parser.add_argument(
        "--debug",
        action  = "store_true",
        default = False,
        help    = "Enable DEBUG-level logging (verbose)"
    )
    return parser.parse_args()


async def main() -> None:
    args = parse_args()
    setup_logging(debug=args.debug)

    engine = GridEngine()

    try:
        await engine.start()
    except (KeyboardInterrupt, asyncio.CancelledError):
        # This is expected when stopping with Ctrl+C
        pass
    finally:
        print("\n⏹  Shutting down gracefully...")
        # Ensure the engine disconnects if it hasn't already
        if hasattr(engine, 'ts') and engine.ts:
            await engine.ts.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
