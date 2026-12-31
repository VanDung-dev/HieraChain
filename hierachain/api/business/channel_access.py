"""Shared access checks for operations that members perform on a channel."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, HTTPException

from hierachain.api.business.channels import _caller_belongs_to_channel
from hierachain.api.ledger.access import authenticated_user_id
from hierachain.api.ledger.depds import get_hierarchy_manager
from hierachain.hierarchical.channel import Channel
from hierachain.hierarchical.channel.governance import ChannelConflict
from hierachain.hierarchical.hierarchy_manager import HierarchyManager
from hierachain.security.verify.api_key_verifier import require_chain_access


@dataclass(frozen=True)
class ChannelCaller:
    manager: HierarchyManager
    channel: Channel
    user_id: str


def _channel_caller(
    channel_id: str,
    context: Annotated[dict[str, object], Depends(require_chain_access)],
    manager: Annotated[HierarchyManager, Depends(get_hierarchy_manager)],
) -> ChannelCaller:
    user_id = authenticated_user_id(context)
    channel = manager.get_channel(channel_id)
    if user_id is None or channel is None or not _caller_belongs_to_channel(channel, {"user_id": user_id}):
        raise HTTPException(404, f"Channel '{channel_id}' not found")
    return ChannelCaller(manager, channel, user_id)


Caller = Annotated[ChannelCaller, Depends(_channel_caller)]


@contextmanager
def channel_errors(missing: str) -> Iterator[None]:
    try:
        yield
    except KeyError as exc:
        raise HTTPException(404, missing) from exc
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ChannelConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(503, "The channel change could not be stored; retry it") from exc
