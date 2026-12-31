from __future__ import annotations

from collections.abc import Sequence

from hierachain.core.block import Block


class ProofLookup:
    def __init__(self) -> None:
        self._newest_at_index: dict[tuple[str, int | float], int] = {}
        self._with_hash: dict[tuple[str, str], tuple[int, ...]] = {}
        self._size: int = 0
        self._tip: Block | None = None

    def newest_at_index(self, chain: Sequence[Block], sub_chain_name: str, block_index: int) -> Block | None:
        self.refresh(chain)
        position = self._newest_at_index.get((sub_chain_name, block_index))
        return None if position is None else chain[position]

    def with_hash(self, chain: Sequence[Block], sub_chain_name: str, proof_hash: str) -> list[Block]:
        self.refresh(chain)
        return [chain[position] for position in self._with_hash.get((sub_chain_name, proof_hash), ())]

    def refresh(self, chain: Sequence[Block]) -> None:
        if self._size and (self._size > len(chain) or chain[self._size - 1] is not self._tip):
            self._newest_at_index.clear()
            self._with_hash.clear()
            self._size = 0
        for position in range(self._size, len(chain)):
            block = chain[position]
            for event in block.to_event_list():
                self._add(event, position)
            self._size = position + 1
            self._tip = block

    def _add(self, event: dict[str, object], position: int) -> None:
        details = event.get("details")
        if event.get("event") != "proof_submission" or not isinstance(details, dict):
            return
        sub_chain_name = details.get("sub_chain_name")
        if not isinstance(sub_chain_name, str):
            return
        metadata = event.get("metadata")
        block_index = metadata.get("latest_block_index") if isinstance(metadata, dict) else None
        if isinstance(block_index, (int, float)):
            self._newest_at_index[sub_chain_name, block_index] = position
        proof_hash = details.get("proof_hash")
        if isinstance(proof_hash, str):
            known = self._with_hash.get((sub_chain_name, proof_hash), ())
            if known[-1:] != (position,):
                self._with_hash[sub_chain_name, proof_hash] = (*known, position)
