"""
services/notification_service.py
=================================
Service for sending notifications/alerts via external systems (e.g. Telegram).
"""

import logging
import aiohttp
import config

logger = logging.getLogger(__name__)


async def notify_telegram(message: str) -> None:
    """
    Send a push alert via the Telegram Bot API.
    Uses credentials configured in config.py.
    """
    token = config.TELEGRAM_BOT_TOKEN
    chat_id = config.TELEGRAM_CHAT_ID

    if not token or not chat_id:
        logger.debug("Telegram notifications are not configured (missing bot token or chat ID).")
        return

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": message,
        "parse_mode": "HTML"
    }

    try:
        # Create a new session for this call. In high frequency systems you'd share
        # a session, but for alerts it's fine and avoids lifetime management complexity.
        async with aiohttp.ClientSession() as session:
            async with session.post(url, json=payload, timeout=10.0) as response:
                if response.status == 200:
                    logger.info("Telegram notification sent successfully.")
                else:
                    err_text = await response.text()
                    logger.error(f"Failed to send Telegram notification: {response.status} - {err_text}")
    except Exception as exc:
        logger.error(f"Error sending Telegram notification: {exc}")
