from collections.abc import Mapping, Sequence
from typing import Protocol, TypedDict, runtime_checkable

from hierachain.config.serialization import JSONValue
from hierachain.core.blockchain import Blockchain


class ChainStatistics(TypedDict, total=False):
    chain_name: str
    chain_type: str | None
    domain_type: str | None
    total_blocks: int
    total_events: int
    unique_entities: int
    submitted_proofs: int
    event_types: dict[str, int]
    created_at: str | float | None
    updated_at: str | float | None


class ChannelLedgerSuffix(TypedDict):
    revision: int
    records: list[JSONValue]


@runtime_checkable
class ChannelLedgerStorage(Protocol):
    def load_channel_records(self, channel_id: str, *, after_sequence: int = 0) -> ChannelLedgerSuffix:
        ...

    def append_channel_record(
        self, channel_id: str, record: Mapping[str, object], *,
        expected_sequence: int, expected_registry_revision: str | None,
    ) -> bool:
        ...


@runtime_checkable
class LedgerStorage(Protocol):
    def save_block(self, block_data: Mapping[str, object]) -> bool:
        ...

    def get_block_by_index(
        self, index: int, chain_name: str | None = None,
    ) -> Mapping[str, object] | None:
        ...

    def store_chain(self, chain: Blockchain) -> bool:
        ...

    def load_chain(self, chain_name: str) -> Mapping[str, object] | None:
        ...

    def list_chains(self) -> Sequence[Mapping[str, object]]:
        ...

    def store_proof(
        self,
        main_chain_name: str,
        sub_chain_name: str,
        proof_hash: str,
        block_index: int,
        metadata: Mapping[str, object],
    ) -> bool:
        ...

    def get_proof_history(self, sub_chain_name: str) -> Sequence[Mapping[str, object]]:
        ...

    def get_entity_events(
        self, entity_id: str, chain_name: str | None = None,
    ) -> Sequence[Mapping[str, object]]:
        ...

    def get_events_by_type(
        self, event_type: str, chain_name: str | None = None,
    ) -> Sequence[Mapping[str, object]]:
        ...

    def get_chain_statistics(self, chain_name: str) -> ChainStatistics:
        ...

    def cleanup_old_data(self, days_to_keep: int = 30) -> bool:
        ...

    def save_hierarchy_registry(
        self,
        state: Mapping[str, object],
        *,
        expected_revision: str | None = None,
        channel_ledgers: Mapping[str, object] | None = None,
    ) -> bool:
        ...

    def load_hierarchy_registry(self) -> Mapping[str, object] | None:
        ...

    def save_consensus_state(self, chain_name: str, state: Mapping[str, object]) -> bool:
        ...

    def load_consensus_state(self, chain_name: str) -> Mapping[str, object] | None:
        ...

    def close(self) -> None:
        ...
