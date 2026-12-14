"""
Channel — secure data channel providing complete isolation between organizations.
"""

from __future__ import annotations

import logging
import math
import threading
import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from hierachain.hierarchical.channel.channel import Channel

logger = logging.getLogger(__name__)


def _on_event_appended(channel: "Channel") -> None:
    block_size = channel.configuration.get("block_size", 500)
    if isinstance(block_size, int) and 0 < block_size <= len(channel.ledger.current_block_events):
        try:
            channel.ledger.finalize_block()
        except Exception:
            logger.exception("Could not finalize accepted channel events for %s", channel.channel_id)
    if channel.ledger.current_block_events:
        channel._schedule_finalization()
    else:
        channel._cancel_finalization()

def _finalization_delay(channel: "Channel") -> float:
    configured = channel.configuration.get("batch_timeout", 2.0)
    timeout: float = 2.0
    if (
        isinstance(configured, (int, float)) and not isinstance(configured, bool)
        and 0 < configured <= threading.TIMEOUT_MAX
    ):
        timeout = float(configured)
    timestamp = channel.ledger.current_block_events[0].get("timestamp")
    if not isinstance(timestamp, (int, float)) or (isinstance(timestamp, float) and not math.isfinite(timestamp)):
        return 0.0
    now = time.time()
    if timestamp <= now - timeout:
        return 0.0
    return max(0.0, timeout - (now - min(now, timestamp)))

def _schedule_finalization(channel: "Channel", minimum_delay: float = 0.0) -> None:
    with channel._lock:
        if channel._finalization_stopped or channel._finalization_timer is not None or not channel.ledger.current_block_events:
            return
        delay = max(minimum_delay, channel._finalization_delay())
        timer = threading.Timer(delay, lambda: channel._finalize_on_timeout(timer))
        timer.daemon = True
        channel._finalization_timer = timer
        timer.start()

def _finalize_on_timeout(channel: "Channel", timer: threading.Timer) -> None:
    try:
        channel._refresh_registry_short()
        with channel._lock:
            if channel._finalization_timer is not timer:
                return
            channel._finalization_timer = None
            if channel._finalization_stopped:
                return
            channel._refresh_ledger()
            if channel.ledger.current_block_events and channel._finalization_delay() == 0.0:
                channel.ledger.finalize_block()
    except Exception:
        logger.exception("Could not finalize channel batch for %s", channel.channel_id)
        channel._schedule_finalization(minimum_delay=1.0)
        return
    channel._schedule_finalization()

def _cancel_finalization(channel: "Channel") -> None:
    with channel._lock:
        if channel._finalization_timer is not None:
            channel._finalization_timer.cancel()
            channel._finalization_timer = None

def _stop_finalization(channel: "Channel") -> None:
    channel._finalization_stopped = True
    timer = channel._finalization_timer
    channel._cancel_finalization()
    is_owned = getattr(channel._lock, "_is_owned", lambda: False)()
    if (
        timer is not None
        and timer.is_alive()
        and timer is not threading.current_thread()
        and not is_owned
    ):
        timer.join(timeout=5)
        if timer.is_alive():
            logger.warning(
                "Channel %s finalization timer did not stop within 5s", channel.channel_id
            )
