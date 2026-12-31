from __future__ import annotations

import logging
import threading
import time
from _thread import RLock
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Protocol, TypeVar

from hierachain.config.serialization import dumps_json
from hierachain.consensus.endorsements import strip_endorsements
from hierachain.consensus.pof_client import FederationPeers
from hierachain.consensus.pof_voter import FederationVoter
from hierachain.consensus.pof_votes import BlockLock, VoteCertificate, VotePhase
from hierachain.consensus.proof_of_federation import ProofOfFederation
from hierachain.core.block import Block
from hierachain.core.block_verifier import get_block_verifier

logger = logging.getLogger(__name__)

_Item = TypeVar("_Item", bound=Mapping[str, object])

_BLOCKS_PER_STATUS = 100
_MAX_PROPOSAL_BYTES = 256 * 1024
_MAX_STATUS_BYTES = 1024 * 1024
_TICK_SECONDS = 1.0
_STOP_TIMEOUT_SECONDS = 15.0


class FederatedChain(Protocol):
    name: str
    lock: RLock
    chain: list[Block]
    pending_events: list[dict[str, object]]
    trusted_public_keys: dict[str, bytes]

    def get_latest_block(self) -> Block:
        ...

    def create_block(self, events: list[dict[str, object]]) -> Block:
        ...

    def seal_block(self, block: Block) -> None:
        ...

    def is_valid_new_block(self, block: Block) -> bool:
        ...

    def commit_federated_block(self, block: Block) -> bool:
        ...

    def adopt_genesis(self, genesis: Block) -> bool:
        ...

    def finalize_block(self) -> Block | None:
        ...


@dataclass(slots=True)
class _Draft:
    parent_hash: str
    view: int
    unsigned: Block
    sealed: Block | None = None


@dataclass(frozen=True, slots=True)
class _PeerStatus:
    tip_index: int
    blocks: list[Block]
    finality: VoteCertificate | None
    genesis: Block | None
    lock: BlockLock | None


def _within(items: Iterable[_Item], max_bytes: int) -> list[_Item]:
    taken: list[_Item] = []
    size: int = 0
    for item in items:
        size += len(dumps_json(item))
        if taken and size > max_bytes:
            break
        taken.append(item)
    return taken


def _parse_block(value: object) -> Block | None:
    if not isinstance(value, Mapping):
        return None
    try:
        return Block.from_verified_dict(value)
    except (KeyError, TypeError, ValueError):
        return None


class FederationRounds:
    __slots__ = ('_chain', '_checked', '_consensus', '_draft', '_peers', '_stopping', '_thread', '_voter')

    def __init__(self, chain: FederatedChain, consensus: ProofOfFederation, peers: FederationPeers) -> None:
        self._chain: FederatedChain = chain
        self._consensus: ProofOfFederation = consensus
        self._peers: FederationPeers = peers
        self._voter: FederationVoter = FederationVoter(consensus)
        self._draft: _Draft | None = None
        self._checked: tuple[str, int] | None = None
        self._stopping: threading.Event = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run_loop, name="federation-rounds", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stopping.set()
        if self._thread is not None:
            self._thread.join(timeout=_STOP_TIMEOUT_SECONDS)
            if self._thread.is_alive():
                logger.warning("Federation rounds did not stop within %.0fs", _STOP_TIMEOUT_SECONDS)

    def _run_loop(self) -> None:
        while not self._stopping.wait(_TICK_SECONDS):
            try:
                self._chain.finalize_block()
            except Exception:
                logger.exception("Federation round failed")

    def own_id(self) -> str | None:
        return self._consensus.own_leader_id()

    def tip_index(self) -> int:
        return self._chain.get_latest_block().index

    def endorse(self, proposal: Block, view: int, genesis: object) -> dict[str, object] | None:
        own_id = self.own_id()
        with self._chain.lock:
            parent = self._parent_of(proposal, genesis)
            if (
                own_id is None
                or parent is None
                or not self._is_current(view, parent)
                or not self._consensus.is_timely(proposal, time.time())
                or not self._consensus.verify_endorsement_proposal(proposal, parent, view)
                or not self._accept_parent(parent, certified=False)
            ):
                return None
            return self._consensus.sign_endorsement(
                strip_endorsements(proposal).hash, own_id, proposal.index, view
            )

    def prepare(
        self, block: Block, view: int, leader_signature: object, justification: VoteCertificate | None,
        genesis: object,
    ) -> str | None:
        with self._chain.lock:
            if self._is_final(block):
                return self._voter.sign("prepare", view, block)
            parent = self._parent_of(block, genesis)
            leader_id = self._consensus.get_current_leader(block.index, view)
            if (
                parent is None
                or leader_id is None
                or not self._is_current(view, parent)
                or not self._voter.is_vote_of(leader_id, leader_signature, "prepare", view, block)
                or not self._accept_parent(parent, self._voter.certifies(justification, "prepare", block))
                or not self._chain.is_valid_new_block(block)
            ):
                return None
            return self._voter.prepare(block, view, justification, self._first_parent(block))

    def commit(self, block: Block, certificate: VoteCertificate, genesis: object) -> str | None:
        if not self._voter.certifies(certificate, "prepare", block):
            return None
        with self._chain.lock:
            if self._is_final(block):
                return self._voter.sign("commit", certificate.view, block)
            if not self._follow(block, genesis) or not self._chain.is_valid_new_block(block):
                return None
            return self._voter.commit(block, certificate, self._first_parent(block))

    def append(self, block: Block, certificate: VoteCertificate, genesis: object) -> bool:
        if not self._voter.certifies(certificate, "commit", block):
            return False
        if block.index > self._chain.get_latest_block().index + 1:
            self._catch_up(self._ask_status())
        with self._chain.lock:
            if self._is_final(block):
                if block.index == len(self._chain.chain) - 1 and self._voter.finality_of(block) is None:
                    self._voter.record_finality(certificate)
                return True
            if block.index < len(self._chain.chain):
                logger.error("Federation certified a block that differs from local block %d", block.index)
                return False
            return self._follow(block, genesis) and self._extend(block, certificate)

    def status(self, height: int) -> dict[str, object]:
        with self._chain.lock:
            blocks = self._chain.chain
            tip = blocks[-1]
            finality = self._voter.finality_of(tip)
            lock = self._voter.lock_at(tip.index + 1)
            return {
                "tip_index": tip.index,
                "blocks": _within(
                    (block.to_dict() for block in blocks[max(1, height):max(1, height) + _BLOCKS_PER_STATUS]),
                    _MAX_STATUS_BYTES,
                ),
                "finality": None if finality is None else finality.to_dict(),
                "genesis": blocks[0].to_dict() if height <= 1 else None,
                "locked_block": None if lock is None else lock.block.to_dict(),
                "lock": None if lock is None else lock.certificate.to_dict(),
            }

    def run_slot(self) -> Block | None:
        parent = self._chain.get_latest_block()
        height = parent.index + 1
        own_id = self.own_id()
        view = self._consensus.view_at(parent, time.time())
        if own_id is None or view is None or self._consensus.get_current_leader(height, view) != own_id:
            return None
        own_lock = self._voter.lock_at(height)
        slot = (parent.hash, view)
        if self._checked == slot and own_lock is None and not self._chain.pending_events:
            return None
        statuses = self._ask_status()
        self._checked = slot
        if self._catch_up(statuses):
            return None
        self._announce_tip(statuses)
        quorum = self._consensus.quorum_at(height)
        if len(statuses) + 1 < quorum:
            logger.warning("PoF block %d is waiting: %d of %d nodes reachable", height, len(statuses) + 1, quorum)
            return None
        lock = self._highest_lock(height, own_lock, statuses)
        if lock is not None and not any(
            self._follow(lock.block, genesis) for genesis in (None, *(status.genesis for status in statuses.values()))
        ):
            return None
        block = lock.block if lock is not None else self._propose(parent, view, own_id, quorum)
        if block is None:
            return None
        return self._decide(block, view, own_id, None if lock is None else lock.certificate, quorum)

    def _decide(
        self, block: Block, view: int, own_id: str, justification: VoteCertificate | None, quorum: int,
    ) -> Block | None:
        genesis = self._genesis_for(block)
        prepared = self._collect("prepare", block, view, own_id, quorum, self.prepare(
            block, view, self._voter.sign("prepare", view, block), justification, None,
        ), {"justification": None if justification is None else justification.to_dict(), "genesis": genesis})
        if prepared is None:
            return None
        committed = self._collect(
            "commit", block, view, own_id, quorum, self.commit(block, prepared, None),
            {"certificate": prepared.to_dict(), "genesis": genesis},
        )
        if committed is None or not self.append(block, committed, None):
            return None
        self._send_final(block, committed)
        return block

    def _collect(
        self, phase: VotePhase, block: Block, view: int, own_id: str, quorum: int,
        own_signature: str | None, body: Mapping[str, object],
    ) -> VoteCertificate | None:
        if own_signature is None:
            return None

        def accept(leader_id: str, reply: Mapping[str, object]) -> str | None:
            signature = reply.get("signature")
            valid = self._voter.is_vote_of(leader_id, signature, phase, view, block)
            return signature if valid and isinstance(signature, str) else None

        votes = self._peers.ask("vote", {
            **body, "phase": phase, "chain_name": self._chain.name, "block": block.to_dict(), "view": view,
            "leader_signature": own_signature,
        }, accept, quorum - 1)
        if len(votes) + 1 < quorum:
            logger.warning("PoF block %d got %d of %d %s votes", block.index, len(votes) + 1, quorum, phase)
            return None
        return VoteCertificate(phase, block.index, view, block.hash, {own_id: own_signature, **votes})

    def _propose(self, parent: Block, view: int, own_id: str, quorum: int) -> Block | None:
        draft: _Draft | None = self._draft
        if draft is None or (draft.parent_hash, draft.view) != (parent.hash, view):
            with self._chain.lock:
                events = _within(self._chain.pending_events, _MAX_PROPOSAL_BYTES)
                if not events or self._chain.get_latest_block() is not parent:
                    return None
                draft = self._draft = _Draft(parent.hash, view, self._chain.create_block(events))
        if draft.sealed is not None:
            return draft.sealed
        unsigned = draft.unsigned
        try:
            leader_copy = self._consensus.finalize_block(unsigned, own_id, view)
        except RuntimeError as exc:
            logger.warning("PoF proposal failed: %s", exc)
            return None
        endorsed = self._peers.ask("endorse", {
            "chain_name": self._chain.name, "block": leader_copy.to_dict(), "view": view,
            "genesis": self._genesis_for(unsigned),
        }, lambda leader_id, reply: self._endorsed_copy(leader_id, reply, unsigned), quorum - 1)
        if len(endorsed) + 1 < quorum:
            logger.warning("PoF block %d got %d of %d endorsements", unsigned.index, len(endorsed) + 1, quorum)
            return None
        sealed = self._consensus.assemble_quorum_block(unsigned, leader_copy, *endorsed.values())
        self._chain.seal_block(sealed)
        draft.sealed = sealed
        return sealed

    def _endorsed_copy(self, leader_id: str, reply: Mapping[str, object], unsigned: Block) -> Block | None:
        details = dict(reply)
        if details.get("leader_id") != leader_id or not self._consensus.verify_endorsement_signature(
            details, unsigned
        ):
            logger.warning("PoF endorsement from %s is invalid", leader_id)
            return None
        return Block(
            index=unsigned.index,
            previous_hash=unsigned.previous_hash,
            timestamp=unsigned.timestamp,
            events=[*unsigned.to_event_list(), {
                "event": "consensus_finalization", "timestamp": time.time(), "details": details,
            }],
            nonce=unsigned.nonce,
            creator_id=unsigned.creator_id,
        )

    def _ask_status(self) -> dict[str, _PeerStatus]:
        height = self._chain.get_latest_block().index + 1
        return self._peers.ask(
            "status", {"chain_name": self._chain.name, "height": height},
            lambda _leader_id, reply: self._parse_status(reply), self._consensus.quorum_at(height) - 1,
        )

    @staticmethod
    def _parse_status(reply: Mapping[str, object]) -> _PeerStatus | None:
        tip_index, raw_blocks = reply.get("tip_index"), reply.get("blocks")
        if type(tip_index) is not int or not isinstance(raw_blocks, list):
            return None
        blocks = [block for raw in raw_blocks if (block := _parse_block(raw)) is not None]
        locked_block = _parse_block(reply.get("locked_block"))
        certificate = VoteCertificate.from_dict(reply.get("lock"))
        return _PeerStatus(
            tip_index,
            blocks if len(blocks) == len(raw_blocks) else [],
            VoteCertificate.from_dict(reply.get("finality")),
            _parse_block(reply.get("genesis")),
            None if locked_block is None or certificate is None else BlockLock(locked_block, certificate),
        )

    def _catch_up(self, statuses: Mapping[str, _PeerStatus]) -> bool:
        start = self._chain.get_latest_block().index
        for leader_id, status in sorted(statuses.items(), key=lambda item: -item[1].tip_index):
            if status.tip_index > self._chain.get_latest_block().index:
                self._pull(leader_id, status)
        return self._chain.get_latest_block().index > start

    def _pull(self, leader_id: str, status: _PeerStatus) -> None:
        genesis = status.genesis
        blocks: list[Block] = []
        parent: Block | None = self._parent_of(status.blocks[0], genesis) if status.blocks else None
        while parent is not None and status.blocks:
            for block in status.blocks:
                if not self._consensus.validate_block(block, parent):
                    logger.warning("Federation history from %s is invalid at block %d", leader_id, block.index)
                    return
                parent = block
            blocks += status.blocks
            if parent.index >= status.tip_index:
                break
            reply = self._peers.ask_one(
                leader_id, "status", {"chain_name": self._chain.name, "height": parent.index + 1},
            )
            page = None if reply is None else self._parse_status(reply)
            if page is None:
                return
            status = page
        finality = status.finality
        if not blocks or finality is None or not self._voter.certifies(finality, "commit", blocks[-1]):
            return
        with self._chain.lock:
            missing = [block for block in blocks if block.index >= len(self._chain.chain)]
            if not missing or not self._follow(missing[0], genesis):
                return
            for block in missing:
                if not self._extend(block, finality if block is missing[-1] else None):
                    return
        logger.info("Federation catch-up from %s reached block %d", leader_id, blocks[-1].index)

    def _announce_tip(self, statuses: Mapping[str, _PeerStatus]) -> None:
        tip = self._chain.get_latest_block()
        finality = self._voter.finality_of(tip)
        if finality is not None and any(status.tip_index < tip.index for status in statuses.values()):
            self._send_final(tip, finality)

    def _send_final(self, block: Block, certificate: VoteCertificate) -> None:
        self._peers.ask("append", {
            "chain_name": self._chain.name, "block": block.to_dict(), "certificate": certificate.to_dict(),
            "genesis": self._genesis_for(block),
        }, lambda _leader_id, reply: reply.get("tip_index"))

    def _highest_lock(
        self, height: int, own_lock: BlockLock | None, statuses: Mapping[str, _PeerStatus],
    ) -> BlockLock | None:
        highest: BlockLock | None = own_lock
        for status in statuses.values():
            lock = status.lock
            if (
                lock is not None
                and lock.block.index == height
                and (highest is None or lock.certificate.view > highest.certificate.view)
                and self._voter.certifies(lock.certificate, "prepare", lock.block)
            ):
                highest = lock
        return highest

    def _is_current(self, view: int, parent: Block) -> bool:
        current = self._consensus.view_at(parent, time.time())
        return current is not None and 0 <= view <= current + 1

    def _is_final(self, block: Block) -> bool:
        blocks = self._chain.chain
        return 0 < block.index < len(blocks) and blocks[block.index].hash == block.hash

    def _is_trusted_genesis(self, genesis: Block) -> bool:
        public_key = self._chain.trusted_public_keys.get(genesis.creator_id or "")
        return (
            genesis.index == 0
            and genesis.previous_hash == "0"
            and genesis.validate_structure()
            and public_key is not None
            and get_block_verifier().verify_block(genesis, None, public_key=public_key).is_valid
        )

    def _parent_of(self, block: Block, genesis: object) -> Block | None:
        tip = self._chain.get_latest_block()
        if block.index != tip.index + 1:
            return None
        if block.previous_hash == tip.hash:
            return tip
        candidate = genesis if isinstance(genesis, Block) else _parse_block(genesis)
        if (
            tip.index != 0
            or candidate is None
            or candidate.hash != block.previous_hash
            or not self._is_trusted_genesis(candidate)
        ):
            return None
        return candidate

    def _accept_parent(self, parent: Block, certified: bool) -> bool:
        if parent.hash == self._chain.get_latest_block().hash:
            return True
        return (certified or self._voter.lock_at(1) is None) and self._chain.adopt_genesis(parent)

    def _follow(self, block: Block, genesis: object) -> bool:
        with self._chain.lock:
            parent = self._parent_of(block, genesis)
            return parent is not None and self._accept_parent(parent, certified=True)

    def _first_parent(self, block: Block) -> Block | None:
        return self._chain.chain[0] if block.index == 1 else None

    def _genesis_for(self, block: Block) -> Mapping[str, object] | None:
        parent = self._first_parent(block)
        return None if parent is None else parent.to_dict()

    def _extend(self, block: Block, certificate: VoteCertificate | None) -> bool:
        if not self._chain.commit_federated_block(block):
            return False
        if certificate is not None and not self._voter.record_finality(certificate):
            logger.error("Could not store the federation certificate for block %d", block.index)
        return True

