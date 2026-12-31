from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Literal, TypeGuard

from hierachain.core.block import Block

VotePhase = Literal["prepare", "commit"]


def _is_height(value: object) -> TypeGuard[int]:
    return type(value) is int and value >= 0


def vote_message(phase: VotePhase, height: int, view: int, block_hash: str) -> bytes:
    return f"hierachain-pof-{phase}-v1:{height}:{view}:{block_hash}".encode()


@dataclass(frozen=True, slots=True)
class VoteCertificate:
    phase: VotePhase
    height: int
    view: int
    block_hash: str
    signatures: Mapping[str, str]

    def to_dict(self) -> dict[str, object]:
        return {
            "phase": self.phase,
            "height": self.height,
            "view": self.view,
            "block_hash": self.block_hash,
            "signatures": dict(self.signatures),
        }

    @classmethod
    def from_dict(cls, value: object) -> VoteCertificate | None:
        if not isinstance(value, Mapping):
            return None
        phase, height, view = value.get("phase"), value.get("height"), value.get("view")
        block_hash, signatures = value.get("block_hash"), value.get("signatures")
        if (
            phase not in ("prepare", "commit")
            or not _is_height(height)
            or not _is_height(view)
            or not isinstance(block_hash, str)
            or not isinstance(signatures, Mapping)
            or not all(isinstance(key, str) and isinstance(item, str) for key, item in signatures.items())
        ):
            return None
        return cls(phase, height, view, block_hash, dict(signatures))


@dataclass(frozen=True, slots=True)
class BlockLock:
    block: Block
    certificate: VoteCertificate


@dataclass(frozen=True, slots=True)
class RoundState:
    height: int = 0
    view: int = 0
    prepared_hash: str = ""
    lock: BlockLock | None = None
    genesis: Block | None = None
    finality: VoteCertificate | None = None

    def at_height(self, height: int) -> RoundState | None:
        if height == self.height:
            return self
        return RoundState(height=height, finality=self.finality) if height > self.height else None

    def prepare(self, view: int, block_hash: str, justified_view: int | None) -> RoundState | None:
        if view < self.view or (view == self.view and self.prepared_hash not in ("", block_hash)):
            return None
        if (
            self.lock is not None
            and self.lock.block.hash != block_hash
            and (justified_view is None or not self.lock.certificate.view <= justified_view < view)
        ):
            return None
        return replace(self, view=view, prepared_hash=block_hash)

    def commit(self, block: Block, certificate: VoteCertificate) -> RoundState | None:
        if certificate.view < self.view:
            return None
        return replace(
            self, view=certificate.view, prepared_hash=block.hash, lock=BlockLock(block, certificate),
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "height": self.height,
            "view": self.view,
            "prepared_hash": self.prepared_hash,
            "locked_block": None if self.lock is None else self.lock.block.to_dict(),
            "lock": None if self.lock is None else self.lock.certificate.to_dict(),
            "genesis": None if self.genesis is None else self.genesis.to_dict(),
            "finality": None if self.finality is None else self.finality.to_dict(),
        }

    @classmethod
    def from_dict(cls, value: object) -> RoundState:
        if value is None:
            return cls()
        if not isinstance(value, Mapping):
            raise ValueError("PoF round state must be a mapping")
        height, view, prepared_hash = value.get("height"), value.get("view"), value.get("prepared_hash")
        if not _is_height(height) or not _is_height(view) or not isinstance(prepared_hash, str):
            raise ValueError("PoF round state is invalid")
        locked_block, genesis = _optional_block(value.get("locked_block")), _optional_block(value.get("genesis"))
        lock, finality = _optional_certificate(value.get("lock")), _optional_certificate(value.get("finality"))
        if (locked_block is None) != (lock is None):
            raise ValueError("PoF round state has an incomplete lock")
        return cls(
            height, view, prepared_hash,
            None if locked_block is None or lock is None else BlockLock(locked_block, lock),
            genesis, finality,
        )


def _optional_block(value: object) -> Block | None:
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise ValueError("PoF round state holds an invalid block")
    return Block.from_verified_dict(value)


def _optional_certificate(value: object) -> VoteCertificate | None:
    certificate = VoteCertificate.from_dict(value)
    if certificate is None and value is not None:
        raise ValueError("PoF round state holds an invalid certificate")
    return certificate
