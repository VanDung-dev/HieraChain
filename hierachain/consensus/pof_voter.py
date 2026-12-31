from __future__ import annotations

import threading
from _thread import RLock
from dataclasses import replace

from hierachain.consensus.pof_votes import BlockLock, RoundState, VoteCertificate, VotePhase, vote_message
from hierachain.consensus.proof_of_federation import ProofOfFederation
from hierachain.core.block import Block
from hierachain.core.cryptographic import verify_signature


class FederationVoter:
    __slots__ = ('_consensus', '_mutex')

    def __init__(self, consensus: ProofOfFederation) -> None:
        self._consensus: ProofOfFederation = consensus
        self._mutex: RLock = threading.RLock()

    def lock_at(self, height: int) -> BlockLock | None:
        state = self._consensus.load_round_state()
        return state.lock if state.height == height else None

    def finality_of(self, block: Block) -> VoteCertificate | None:
        finality = self._consensus.load_round_state().finality
        return finality if finality is not None and finality.block_hash == block.hash else None

    def certifies(self, certificate: VoteCertificate | None, phase: VotePhase, block: Block) -> bool:
        return (
            certificate is not None
            and certificate.phase == phase
            and certificate.height == block.index
            and certificate.block_hash == block.hash
            and self._consensus.verify_quorum_signatures(
                vote_message(phase, block.index, certificate.view, block.hash),
                [
                    {"validator_id": validator_id, "signature": signature}
                    for validator_id, signature in certificate.signatures.items()
                ],
                block_index=block.index,
            )
        )

    def is_vote_of(
        self, validator_id: str, signature: object, phase: VotePhase, view: int, block: Block,
    ) -> bool:
        public_key = self._consensus.public_key_at(block.index, validator_id)
        return (
            public_key is not None
            and isinstance(signature, str)
            and verify_signature(public_key, vote_message(phase, block.index, view, block.hash), signature)
        )

    def sign(self, phase: VotePhase, view: int, block: Block) -> str | None:
        return self._consensus.sign_vote(vote_message(phase, block.index, view, block.hash))

    def prepare(
        self, block: Block, view: int, justification: VoteCertificate | None, genesis: Block | None,
    ) -> str | None:
        justified_view = (
            justification.view
            if justification is not None and self.certifies(justification, "prepare", block) else None
        )
        with self._mutex:
            current = self._consensus.load_round_state().at_height(block.index)
            voted = None if current is None else current.prepare(view, block.hash, justified_view)
            return self._cast(voted, "prepare", view, block, genesis)

    def commit(self, block: Block, certificate: VoteCertificate, genesis: Block | None) -> str | None:
        if not self.certifies(certificate, "prepare", block):
            return None
        with self._mutex:
            current = self._consensus.load_round_state().at_height(block.index)
            voted = None if current is None else current.commit(block, certificate)
            return self._cast(voted, "commit", certificate.view, block, genesis)

    def record_finality(self, certificate: VoteCertificate) -> bool:
        with self._mutex:
            current = self._consensus.load_round_state()
            if certificate.height < current.height:
                return self._consensus.save_round_state(replace(current, finality=certificate))
            return self._consensus.save_round_state(
                RoundState(height=certificate.height + 1, finality=certificate)
            )

    def _cast(
        self, voted: RoundState | None, phase: VotePhase, view: int, block: Block, genesis: Block | None,
    ) -> str | None:
        if voted is None or not self._consensus.save_round_state(replace(voted, genesis=genesis)):
            return None
        return self.sign(phase, view, block)
