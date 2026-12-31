from collections.abc import Iterator
from time import monotonic, sleep
from uuid import uuid4

import pytest

from docker.stress.real_stress_client import REAL_REQUESTS, RealStressClient, generate_event, sign_event

pytestmark = [
    pytest.mark.stress,
    pytest.mark.skipif(not REAL_REQUESTS, reason="Proof tests require live node APIs"),
]


@pytest.fixture
def ledger() -> Iterator[tuple[RealStressClient, str]]:
    client = RealStressClient()
    try:
        assert client.wait_for_nodes(timeout=30)
        yield client, next(iter(client.node_status))
    finally:
        client.session.close()


def submit_records(
    client: RealStressClient, node: str, chain: str, count: int, *, entity: str | None = None,
) -> set[str]:
    submitted = set()
    for _ in range(count):
        event = generate_event()
        if entity is not None:
            event["entity_id"] = entity
            sign_event(event)
        assert client.submit_event(node, event, chain_name=chain)
        entity_id = event["entity_id"]
        assert isinstance(entity_id, str)
        submitted.add(entity_id)
    return submitted


def wait_for_records(client: RealStressClient, node: str, chain: str, expected: set[str]) -> set[str]:
    url = f"{client.node_status[node].url}/api/ledger/chains/{chain}/blocks"
    deadline = monotonic() + 30
    while monotonic() < deadline:
        response = client.session.get(url, params={"limit": 100}, timeout=5)
        assert response.status_code == 200, response.text
        committed = {
            event.get("entity_id")
            for block in response.json()["blocks"] for event in block["events"]
        }
        if expected <= committed:
            return committed
        sleep(0.2)
    raise AssertionError(f"{node} did not finalize all submitted records in {chain}")


def test_create_subchain_and_finalize_records(ledger: tuple[RealStressClient, str]) -> None:
    client, node = ledger
    chain = f"proof_records_{uuid4().hex[:8]}"
    assert client.create_chain(node, chain)
    records = submit_records(client, node, chain, 100)
    assert len(records) == 100
    wait_for_records(client, node, chain, records)


def test_subchains_keep_their_own_records(ledger: tuple[RealStressClient, str]) -> None:
    client, node = ledger
    suffix = uuid4().hex[:8]
    chains = [f"proof_{letter}_{suffix}" for letter in "abc"]
    by_chain = {}
    for chain in chains:
        assert client.create_chain(node, chain)
        by_chain[chain] = submit_records(client, node, chain, 1)
    for chain, expected in by_chain.items():
        committed = wait_for_records(client, node, chain, expected)
        assert all(not committed & others for name, others in by_chain.items() if name != chain)


def test_submit_proof_to_local_main_chain(ledger: tuple[RealStressClient, str]) -> None:
    client, node = ledger
    chain = f"proof_anchor_{uuid4().hex[:8]}"
    assert client.create_chain(node, chain)
    wait_for_records(client, node, chain, submit_records(client, node, chain, 50))
    base = f"{client.node_status[node].url}/api/ledger"
    stats_url = f"{base}/chains/main_chain/stats"
    before = client.session.get(stats_url, timeout=5)
    assert before.status_code == 200, before.text
    proof = client.session.post(f"{base}/chains/{chain}/submit-proof", timeout=15)
    assert proof.status_code == 200, proof.text
    after = client.session.get(stats_url, timeout=5)
    assert after.status_code == 200, after.text
    assert after.json()["proof_count"] > before.json()["proof_count"]


def test_trace_entity_across_local_subchains(ledger: tuple[RealStressClient, str]) -> None:
    client, node = ledger
    suffix = uuid4().hex[:8]
    entity = f"trace_record_{suffix}"
    chains = {f"proof_trace_{letter}_{suffix}" for letter in "ab"}
    for chain in chains:
        assert client.create_chain(node, chain)
        wait_for_records(client, node, chain, submit_records(client, node, chain, 1, entity=entity))
    base = f"{client.node_status[node].url}/api/ledger"
    response = client.session.get(f"{base}/entities/{entity}/trace", timeout=10)
    assert response.status_code == 200, response.text
    assert set(response.json()["chains"]) == chains
