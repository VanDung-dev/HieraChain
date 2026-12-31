import socket
import threading
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
import uvicorn
from fastapi import FastAPI

from hierachain.api.internal_pof import router
from hierachain.api.ledger.depds import get_hierarchy_manager
from hierachain.consensus.pof_client import HttpFederationPeers
from hierachain.hierarchical.main_chain import MainChain
from hierachain.hierarchical.main_chain.federation import FederationRounds
from tests.support.clock import ManualClock
from tests.support.federation_network import configured_network

LEADER_IDS = ("leader-a", "leader-b", "leader-c", "leader-d")


@contextmanager
def _running_node(chain: MainChain, rounds: FederationRounds | None, listener: socket.socket) -> Iterator[None]:
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_hierarchy_manager] = lambda: SimpleNamespace(
        main_chain=chain, federation_rounds=rounds,
    )
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    try:
        yield
    finally:
        server.should_exit = True
        thread.join(timeout=10)


def test_three_nodes_finalize_over_real_sockets_while_the_fourth_is_down(
    manual_clock: ManualClock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    listeners = {leader_id: socket.create_server(("127.0.0.1", 0)) for leader_id in LEADER_IDS}
    network = configured_network(manual_clock, tmp_path, monkeypatch, LEADER_IDS, {
        leader_id: f"http://127.0.0.1:{listener.getsockname()[1]}" for leader_id, listener in listeners.items()
    })
    listeners.pop("leader-d").close()
    network.down = {"leader-d"}

    with ExitStack() as running:
        for leader_id, listener in listeners.items():
            chain = network.chains[leader_id]
            rounds = chain.join_federation(HttpFederationPeers)
            running.enter_context(_running_node(chain, rounds, listener))
        for leader_id in listeners:
            network.submit(leader_id, f"item-{leader_id}")
        network.run(80)

    assert len({tuple(network.hashes(leader_id)) for leader_id in listeners}) == 1
    assert sorted(map(str, network.entities("leader-a"))) == [f"item-{leader_id}" for leader_id in listeners]
