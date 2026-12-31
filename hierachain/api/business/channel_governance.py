"""API business — channel changes endorsed by the member organizations."""

from typing import Annotated

from fastapi import APIRouter, Body

from hierachain.api.business.channel_access import Caller, channel_errors
from hierachain.api.business.schemas import ChannelProposalRequest, ChannelProposalResponse
from hierachain.config.secure_logging import SecureLogger
from hierachain.hierarchical.channel.governance import ChannelProposal

router = APIRouter(prefix="/channels/{channel_id}", tags=["HieraChain-business"])
api_logger = SecureLogger("hierachain.api.business.governance")

_MISSING = "Proposal or organization not found"


def _response(proposal: ChannelProposal, applied: bool = False) -> ChannelProposalResponse:
    return ChannelProposalResponse.model_validate({**proposal, "status": "applied" if applied else "pending"})


def _audit(action: str, caller: Caller, org_id: str, proposal_id: str) -> None:
    api_logger.audit(
        action=action, resource="channel_proposal", success=True, actor=caller.user_id,
        channel_id=caller.channel.channel_id, org_id=org_id, proposal_id=proposal_id,
    )


@router.get("/proposals")
def list_proposals(caller: Caller) -> list[ChannelProposalResponse]:
    return [_response(proposal) for proposal in caller.channel.pending_changes()]


@router.post("/organizations/{org_id}/proposals")
def propose(
    org_id: str, request: Annotated[ChannelProposalRequest, Body(discriminator="action")], caller: Caller,
) -> ChannelProposalResponse:
    with channel_errors(_MISSING):
        proposal, applied = caller.channel.propose_change(
            request.action, request.parameters.model_dump(exclude_none=True), org_id, caller.user_id,
            caller.manager.channel_organization,
        )
    _audit("propose", caller, org_id, proposal["proposal_id"])
    return _response(proposal, applied)


@router.post("/organizations/{org_id}/proposals/{proposal_id}/endorsements")
def endorse(org_id: str, proposal_id: str, caller: Caller) -> ChannelProposalResponse:
    with channel_errors(_MISSING):
        proposal, applied = caller.channel.endorse_change(
            proposal_id, org_id, caller.user_id, caller.manager.channel_organization,
        )
    _audit("endorse", caller, org_id, proposal_id)
    return _response(proposal, applied)


@router.delete("/organizations/{org_id}/proposals/{proposal_id}", status_code=204)
def withdraw(org_id: str, proposal_id: str, caller: Caller) -> None:
    with channel_errors(_MISSING):
        caller.channel.withdraw_change(proposal_id, org_id, caller.user_id)
    _audit("withdraw", caller, org_id, proposal_id)
