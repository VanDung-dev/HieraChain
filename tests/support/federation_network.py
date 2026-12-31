from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import TypeVar

import pytest
from fastapi import HTTPException

from hierachain.api import internal_pof
from hierachain.config.settings import get_settings
from hierachain.consensus.proof_of_federation import ProofOfFederation
from hierachain.core.block import Block
from hierachain.core.cryptographic import KeyPair
from hierachain.core.identity_loader import NodeIdentity, load_trusted_block_keys
from hierachain.hierarchical.main_chain import MainChain
from hierachain.hierarchical.main_chain.federation import FederationRounds
from tests.support.clock import ManualClock

_Accepted = TypeVar("_Accepted")

_HANDLERS = {
    "status": internal_pof._status,
    "endorse": internal_pof._endorse,
    "vote": internal_pof._vote,
    "append": internal_pof._append,
}


class ConsensusStore:
    def __init__(self) -> None:
        self.states: dict[str, str] = {}
        self.fail: bool = False

    def save_consensus_state(self, chain_name: str, state: Mapping[str, object]) -> bool:
        if self.fail:
            return False
        self.states[chain_name] = json.dumps(state)
        return True

    def load_consensus_state(self, chain_name: str) -> object:
        saved = self.states.get(chain_name)
        return None if saved is None else json.loads(saved)


class _Link:
    def __init__(self, network: FederationNetwork, sender: str) -> None:
        self._network: FederationNetwork = network
        self._sender: str = sender

    def ask(
        self, path: str, body: Mapping[str, object],
        accept: Callable[[str, Mapping[str, object]], _Accepted | None],
        enough: int | None = None,
    ) -> dict[str, _Accepted]:
        accepted: dict[str, _Accepted] = {}
        for receiver in self._network.receivers(self._sender):
            reply = self.ask_one(receiver, path, body)
            value = None if reply is None else accept(receiver, reply)
            if value is not None:
                accepted[receiver] = value
            if enough is not None and len(accepted) >= enough:
                break
        return accepted

    def ask_one(self, leader_id: str, path: str, body: Mapping[str, object]) -> Mapping[str, object] | None:
        if not self._network.delivers(self._sender, leader_id, path):
            return None
        try:
            reply = self._network.answer(
                self._network.instance(self._sender, leader_id), path, json.loads(json.dumps(body))
            )
        except HTTPException:
            return None
        return json.loads(json.dumps(reply)) if self._network.delivers(leader_id, self._sender, path) else None


class FederationNetwork:
    def __init__(self, clock: ManualClock, trusted_keys_file: str, keys: Mapping[str, KeyPair]) -> None:
        self.clock: ManualClock = clock
        self.keys: Mapping[str, KeyPair] = keys
        self.down: set[str] = set()
        self.loses: Callable[[str, str, str], bool] = lambda _sender, _receiver, _path: False
        self.order: Callable[[list[str]], list[str]] = lambda receivers: receivers
        self._trusted_keys: dict[str, bytes] = load_trusted_block_keys(trusted_keys_file)
        self.twins: dict[str, str] = {}
        self.sees_twin: Callable[[str], bool] = lambda _sender: False
        self.tamper: Callable[[str, str, Mapping[str, object]], Mapping[str, object] | None] = (
            lambda _instance, _path, _body: None
        )
        self.stores: dict[str, ConsensusStore] = {node_id: ConsensusStore() for node_id in keys}
        self._rounds: dict[str, FederationRounds] = {}
        self.chains: dict[str, MainChain] = {}
        for node_id in keys:
            self.chains[node_id] = self._start(node_id)
            clock.advance(0.5)

    def add_twin(self, node_id: str) -> str:
        twin = f"{node_id}-twin"
        self.twins[twin] = node_id
        self.stores[twin] = ConsensusStore()
        self.chains[twin] = self._start(twin)
        return twin

    def instance(self, sender: str, receiver: str) -> str:
        twin = next((twin for twin, node_id in self.twins.items() if node_id == receiver), None)
        return twin if twin is not None and self.sees_twin(sender) else receiver

    def answer(self, instance: str, path: str, body: Mapping[str, object]) -> Mapping[str, object]:
        return self.tamper(instance, path, body) or _HANDLERS[path](self.rounds(instance), body)

    def _start(self, instance: str) -> MainChain:
        node_id = self.twins.get(instance, instance)
        keypair = self.keys[node_id]
        chain = MainChain(
            "MainChain", "proof_of_federation",
            NodeIdentity({
                "node_id": node_id, "msp_id": f"{node_id}-msp",
                "signing_key": keypair.private_key, "signing_public_key": keypair.public_key,
            }),
            self._trusted_keys,
        )
        consensus = chain.consensus
        assert isinstance(consensus, ProofOfFederation)
        rounds = chain.join_federation(lambda _own_leader_id: _Link(self, instance))
        assert rounds is not None
        self._rounds[instance] = rounds
        consensus.bind_consensus_storage(self.stores[instance], chain.name)
        chain._restore_federation_genesis(consensus)
        return chain

    def rounds(self, node_id: str) -> FederationRounds:
        return self._rounds[node_id]

    def restart(self, node_id: str) -> None:
        blocks = list(self.chains[node_id].chain)
        chain = self._start(node_id)
        if len(blocks) > 1:
            chain.restore_chain_blocks(blocks)
        self.chains[node_id] = chain

    def receivers(self, sender: str) -> list[str]:
        return self.order([node_id for node_id in self.keys if node_id != self.twins.get(sender, sender)])

    def delivers(self, sender: str, receiver: str, path: str) -> bool:
        return not {sender, receiver} & self.down and not self.loses(sender, receiver, path)

    def submit(self, node_id: str, entity_id: str) -> None:
        self.chains[node_id].add_event({
            "entity_id": entity_id, "event": "quality_check", "timestamp": self.clock.now, "details": {},
        })

    def tick(self, seconds: float = 1.0) -> list[Block]:
        self.clock.advance(seconds)
        blocks = [
            self.chains[node_id].finalize_block() for node_id in list(self.chains) if node_id not in self.down
        ]
        return [block for block in blocks if block is not None]

    def run(self, seconds: int) -> None:
        for _ in range(seconds):
            self.tick()

    def leader(self) -> str:
        chain = max(self.chains.values(), key=lambda candidate: len(candidate.chain))
        consensus = chain.consensus
        assert isinstance(consensus, ProofOfFederation)
        parent = chain.get_latest_block()
        leader = consensus.get_current_leader(parent.index + 1, consensus.view_at(parent, self.clock.now) or 0)
        assert leader is not None
        return leader

    def hashes(self, node_id: str) -> list[str]:
        return [block.hash for block in self.chains[node_id].chain]

    def entities(self, node_id: str) -> list[object]:
        return [
            event.get("entity_id") for block in self.chains[node_id].chain[1:] for event in block.to_event_list()
            if event.get("event") == "quality_check"
        ]


def configured_network(
    clock: ManualClock, directory: Path, monkeypatch: pytest.MonkeyPatch, node_ids: Iterable[str],
    base_urls: Mapping[str, str] | None = None,
) -> FederationNetwork:
    keys = {node_id: KeyPair.generate() for node_id in node_ids}
    trusted = directory / "trusted.json"
    trusted.write_text(json.dumps({node_id: pair.public_key for node_id, pair in keys.items()}))
    monkeypatch.setattr(get_settings(), "POF_TRANSPORT_TOKEN", "")
    monkeypatch.setenv("HRC_POF_VALIDATORS", json.dumps({
        node_id: {
            "public_key": pair.public_key, "transport_token": f"token-{node_id}",
            "base_url": (base_urls or {}).get(node_id, f"https://{node_id}.test"),
        }
        for node_id, pair in keys.items()
    }))
    return FederationNetwork(clock, str(trusted), keys)
