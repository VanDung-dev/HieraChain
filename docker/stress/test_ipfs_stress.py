"""
IPFS Stress Tests.

Tests IPFS storage under load:
1. Pre-upload data to IPFS, submit events with CID references
2. Query blocks with resolve_cid=true
3. Measure throughput for IPFS-backed event flow

Requires running HieraChain nodes with IPFS enabled.
"""

import os
import random
import time
from typing import NotRequired, TypedDict

import pytest

from docker.stress.real_stress_client import (
    DEFAULT_CHAIN_NAME,
    REAL_REQUESTS,
    RealStressClient,
)
from hierachain.api.storage.ipfs_client import IPFSClient

IPFS_HOST = os.getenv("HRC_IPFS_HOST", "/ip4/127.0.0.1/tcp/5001")
IPFS_ENABLED = os.getenv("HRC_IPFS_ENABLED", "false").lower() == "true"
CHAIN_NAME = os.getenv("STRESS_CHAIN_NAME", DEFAULT_CHAIN_NAME)

pytestmark = [
    pytest.mark.skipif(
        not REAL_REQUESTS,
        reason="Real network tests disabled (set REAL_REQUESTS=true)",
    ),
    pytest.mark.stress,
]


def _check_ipfs() -> bool:
    if not IPFS_ENABLED:
        return False
    try:
        with IPFSClient(ipfs_host=IPFS_HOST) as client:
            client.get_daemon_version()
        return True
    except Exception:
        return False


class IPFSReference(TypedDict):
    cid: str
    nonce: str | None
    metadata: dict[str, str]
    expected_data: NotRequired[dict[str, str | int | float]]


class IPFSSubmission(TypedDict):
    status: int
    body: object


def _preload_ipfs_data(count: int) -> list[IPFSReference]:
    """Pre-load data to IPFS and return list of {cid, nonce, metadata} dicts."""
    key_hex = os.getenv("HRC_IPFS_ENCRYPTION_KEY")
    if key_hex is None or len(key_hex) != 64 or any(
        char not in "0123456789abcdefABCDEF" for char in key_hex
    ):
        raise RuntimeError(
            "IPFS stress payload resolution requires HRC_IPFS_ENCRYPTION_KEY to be "
            "set to the stable 64-character hex key shared with the HieraChain nodes"
        )

    client = IPFSClient(
        ipfs_host=IPFS_HOST,
        encryption_key=bytes.fromhex(key_hex),
        auto_pin=True,
    )
    results: list[IPFSReference] = []
    try:
        for i in range(count):
            data: dict[str, str | int | float] = {
                "stress_id": i,
                "payload": "x" * random.randint(100, 500),
                "timestamp": time.time(),
            }
            metadata = {"stress_run": str(int(time.time()))}
            result = client.upload_json(data, encrypt=True, metadata=metadata)
            results.append({
                "cid": result["cid"],
                "nonce": result["nonce"],
                "metadata": metadata,
                "expected_data": data,
            })
    finally:
        client.close()
    return results


def _generate_ipfs_event(ipfs_ref: IPFSReference, entity_id: str) -> dict[str, object]:
    """Generate an event referencing IPFS data."""
    from docker.stress.real_stress_client import (
        _canonicalize_for_signing,
        _get_stress_signer,
    )

    _, sender_hex = _get_stress_signer()
    event: dict[str, object] = {
        "entity_id": entity_id,
        "event_type": "ipfs_stress_test",
        "details_cid": ipfs_ref["cid"],
        "details_nonce": ipfs_ref["nonce"],
        "details_metadata": ipfs_ref["metadata"],
        "sender": sender_hex,
    }
    signing_key, _ = _get_stress_signer()
    signature = signing_key.sign(_canonicalize_for_signing(event))
    event["signature"] = "0x" + signature.signature.hex()
    return event


class TestIPFSStress:
    """Stress tests for IPFS-backed event workflow."""

    def _ensure_chain(self, client: RealStressClient) -> bool:
        """Prepare the generic chain through the current ledger creation API."""
        return client.create_chains_on_nodes(CHAIN_NAME)

    def _submit_ipfs_event(
        self, node_url: str, entity_id: str, ipfs_ref: IPFSReference, client: RealStressClient
    ) -> IPFSSubmission:
        event = _generate_ipfs_event(ipfs_ref, entity_id)
        resp = client.session.post(
            f"{node_url}/api/ledger/chains/{CHAIN_NAME}/events",
            json=event,
            timeout=30,
        )
        return {"status": resp.status_code, "body": resp.json() if resp.ok else resp.text}

    @pytest.mark.skipif(
        not _check_ipfs(),
        reason="IPFS daemon not available",
    )
    def test_ipfs_connectivity(self) -> None:
        """Verify IPFS daemon is reachable before stress tests."""
        with IPFSClient(ipfs_host=IPFS_HOST) as client:
            version = client.get_daemon_version()
        print(f"\nIPFS daemon: v{version['version']}")

    @pytest.mark.stress
    @pytest.mark.skipif(
        not _check_ipfs(),
        reason="IPFS daemon not available",
    )
    def test_ipfs_upload_stress(self) -> None:
        """Stress test IPFS upload throughput."""
        COUNT = 50
        with IPFSClient(ipfs_host=IPFS_HOST, auto_pin=True) as client:
            start = time.time()
            results = []
            for i in range(COUNT):
                data = {"index": i, "data": "y" * 1000}
                t0 = time.time()
                client.upload_json(data, encrypt=True)
                results.append(time.time() - t0)

            total = time.time() - start
            avg = sum(results) / len(results)
            print(f"\nUploaded {COUNT} IPFS entries in {total:.2f}s")
            print(f"Avg upload time: {avg*1000:.2f}ms")
            print(f"Throughput: {COUNT/total:.1f} entries/sec")

    @pytest.mark.stress
    @pytest.mark.skipif(
        not (_check_ipfs() and RealStressClient().wait_for_nodes(timeout=10)),
        reason="Both IPFS and HieraChain API required",
    )
    def test_ipfs_event_stress(self) -> None:
        """Submit events with IPFS CIDs under load.

        Pre-loads data to IPFS, then submits events referencing CIDs.
        """
        # Pre-load IPFS data
        ipfs_refs = _preload_ipfs_data(20)
        print(f"\nPre-loaded {len(ipfs_refs)} entries to IPFS")

        # Stress client setup
        stress_client = RealStressClient()
        if not stress_client.wait_for_nodes(timeout=10):
            pytest.skip("No HieraChain nodes available")

        assert self._ensure_chain(stress_client), "Could not prepare IPFS stress chain on all target nodes"

        healthy = [nid for nid, s in stress_client.node_status.items() if s.is_healthy]
        if not healthy:
            pytest.skip("No healthy nodes")
        node_id = healthy[0]
        node_url = stress_client.node_status[node_id].url

        # Submit events
        success: int = 0
        fail: int = 0
        times = []
        entity_id = f"ipfs_stress_run_{int(time.time())}"

        for i, ref in enumerate(ipfs_refs):
            t0 = time.time()
            result = self._submit_ipfs_event(node_url, entity_id, ref, stress_client)
            elapsed = time.time() - t0
            times.append(elapsed)
            if result["status"] in (200, 201):
                success += 1
            else:
                fail += 1

        avg = sum(times) / len(times) if times else 0
        print("\n=== IPFS Event Stress Results ===")
        print(f"Submitted: {len(ipfs_refs)}")
        print(f"Success: {success}")
        print(f"Failed: {fail}")
        print(f"Avg response: {avg*1000:.2f}ms")
        success_rate = success / len(ipfs_refs) if ipfs_refs else 0
        print(f"Success rate: {success_rate*100:.1f}%")
        assert success_rate >= 0.8, f"Success rate too low: {success_rate*100:.1f}%"

    @pytest.mark.stress
    @pytest.mark.skipif(
        not (_check_ipfs() and RealStressClient().wait_for_nodes(timeout=10)),
        reason="Both IPFS and HieraChain API required",
    )
    def test_ipfs_resolve_stress(self) -> None:
        """Query blocks with resolve_cid=true under load.

        Submits events with IPFS CIDs, then queries blocks
        with resolve_cid=true to measure resolution throughput.
        """
        # Pre-load IPFS data and submit events
        ipfs_refs = _preload_ipfs_data(10)
        print(f"\nPre-loaded {len(ipfs_refs)} entries to IPFS")

        stress_client = RealStressClient()
        if not stress_client.wait_for_nodes(timeout=10):
            pytest.skip("No HieraChain nodes available")

        assert self._ensure_chain(stress_client), "Could not prepare IPFS stress chain on all target nodes"

        healthy = [nid for nid, s in stress_client.node_status.items() if s.is_healthy]
        if not healthy:
            pytest.skip("No healthy nodes")
        node_id = healthy[0]
        node_url = stress_client.node_status[node_id].url

        # Submit events
        entity_id = f"ipfs_resolve_run_{int(time.time())}"

        for ref in ipfs_refs:
            result = self._submit_ipfs_event(node_url, entity_id, ref, stress_client)
            assert result["status"] in (200, 201), result["body"]

        blocks_url = f"{node_url}/api/ledger/chains/{CHAIN_NAME}/blocks"
        resolve_limit = len(ipfs_refs) * 2
        expected_cids = {ref["cid"] for ref in ipfs_refs}
        committed_cids: set[str] = set()
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            latest = stress_client.session.get(f"{blocks_url}?limit=1", timeout=10)
            assert latest.status_code == 200
            offset = max(0, latest.json()["total_blocks"] - resolve_limit)
            committed = stress_client.session.get(f"{blocks_url}?offset={offset}&limit={resolve_limit}", timeout=10)
            assert committed.status_code == 200
            committed_cids = {event["details_cid"] for block in committed.json()["blocks"]
                              for event in block.get("events", []) if "details_cid" in event}
            if expected_cids <= committed_cids:
                break
            time.sleep(1)
        assert expected_cids <= committed_cids, "Submitted IPFS references were not committed within 120s"

        # Query the newest blocks with resolution
        resolve_start = time.time()
        resp = stress_client.session.get(
            f"{blocks_url}?offset={offset}&limit={resolve_limit}&resolve_cid=true",
            timeout=30,
        )
        resolve_time = time.time() - resolve_start

        assert resp.status_code == 200
        data = resp.json()
        assert data.get("resolved") is True
        blocks = data["blocks"]
        event_count = sum(len(b.get("events", [])) for b in blocks)
        events_by_cid = {
            event["details_cid"]: event
            for block in blocks
            for event in block.get("events", [])
            if "details_cid" in event
        }

        for ref in ipfs_refs:
            event = events_by_cid.get(ref["cid"])
            assert event is not None, f"Event with CID {ref['cid']} was not returned"
            assert event.get("details") == ref["expected_data"], (
                f"CID {ref['cid']} did not resolve to its uploaded payload"
            )

        print("\n=== IPFS Resolve Stress Results ===")
        print(f"Blocks retrieved: {len(blocks)}")
        print(f"Events found: {event_count}")
        print(f"Resolve query time: {resolve_time*1000:.2f}ms")
