"""
API runtime context and shared service references.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from hierachain.network.network_client import NetworkClient

_p2p_client: NetworkClient | None = None


def get_p2p_client() -> NetworkClient | None:
    """Get the active P2P NetworkClient instance."""
    return _p2p_client


def set_p2p_client(client: NetworkClient | None) -> None:
    """Set the active P2P NetworkClient instance."""
    global _p2p_client
    _p2p_client = client
