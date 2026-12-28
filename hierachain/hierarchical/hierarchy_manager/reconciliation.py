from __future__ import annotations

import logging
import threading
import time
from _thread import LockType
from collections.abc import Callable
from typing import TYPE_CHECKING, Literal, TypedDict

from hierachain.adapters.database.contract import LedgerStorage
from hierachain.consensus.ordering.storage import _block_from_dict
from hierachain.core.blockchain import Blockchain
from hierachain.core.proof_contract import has_unanchored_events
from hierachain.network.remote_anchor import RemoteAnchorError, RemoteMainChainClient, load_anchor_receipt

if TYPE_CHECKING:
    from hierachain.hierarchical.hierarchy_manager.contracts import HierarchyHost
    from hierachain.hierarchical.sub_chain.base import SubChain

logger = logging.getLogger(__name__)

CheckStatus = Literal["matched", "pending", "unverified", "mismatch"]

_SEVERITY: tuple[CheckStatus, ...] = ("matched", "pending", "unverified", "mismatch")
_FIRST_RUN_DELAY_SECONDS = 5.0
_STORED_BLOCKS_PER_RUN = 200
_STOP_TIMEOUT_SECONDS = 15.0


class CheckResult(TypedDict):
    status: CheckStatus
    detail: str | None


class SubChainReconciliation(TypedDict):
    stored_blocks: CheckResult
    main_chain: CheckResult
    witness: CheckResult | None


class LedgerReconciliation(TypedDict):
    timestamp: float | None
    status: CheckStatus
    main_chain_blocks: CheckResult
    sub_chains: dict[str, SubChainReconciliation]


def _result(status: CheckStatus, detail: str | None = None) -> CheckResult:
    return {"status": status, "detail": detail}


def _first_difference(chain: Blockchain, anchored: dict[int, str]) -> int | None:
    blocks = chain.chain
    return next(
        (
            index for index, block_hash in sorted(anchored.items())
            if not 0 <= index < len(blocks) or blocks[index].hash != block_hash
        ),
        None,
    )


class LedgerReconciler:
    def __init__(self, manager: HierarchyHost, witness: RemoteMainChainClient | None) -> None:
        self._manager: HierarchyHost = manager
        self._witness: RemoteMainChainClient | None = witness
        self._stored_cursors: dict[str, int] = {}
        self._proof_cursors: dict[str, int] = {}
        self._run_lock: LockType = threading.Lock()
        self._stopping: threading.Event = threading.Event()
        self._thread: threading.Thread | None = None
        self._latest: LedgerReconciliation = {
            "timestamp": None,
            "status": "pending",
            "main_chain_blocks": _result("pending", "Reconciliation has not run yet"),
            "sub_chains": {},
        }

    def latest(self) -> LedgerReconciliation:
        return self._latest

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run_loop, name="ledger-reconciler", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stopping.set()
        if self._thread is not None:
            self._thread.join(timeout=_STOP_TIMEOUT_SECONDS)
            if self._thread.is_alive():
                logger.warning("Ledger reconciler did not stop within %.0fs", _STOP_TIMEOUT_SECONDS)

    def run_once(self) -> LedgerReconciliation:
        with self._run_lock:
            main_chain = self._manager.main_chain
            if main_chain.pending_events:
                main_chain.finalize_block()
            main_result = self._check(
                main_chain.name,
                lambda: self._check_stored_blocks(main_chain, main_chain.durable_proof_storage()),
            )
            sub_chains: dict[str, SubChainReconciliation] = {}
            for name, chain in list(self._manager.sub_chains.items()):
                if self._stopping.is_set():
                    break
                sub_chains[name] = self._reconcile_sub_chain(name, chain)
            results: list[CheckResult] = [main_result]
            for checks in sub_chains.values():
                results += [checks["stored_blocks"], checks["main_chain"]]
                if checks["witness"] is not None:
                    results.append(checks["witness"])
            self._latest = {
                "timestamp": time.time(),
                "status": max((result["status"] for result in results), key=_SEVERITY.index),
                "main_chain_blocks": main_result,
                "sub_chains": sub_chains,
            }
            return self._latest

    def _run_loop(self) -> None:
        delay: float = _FIRST_RUN_DELAY_SECONDS
        while not self._stopping.wait(delay):
            try:
                self.run_once()
            except Exception:
                logger.exception("Ledger reconciliation failed")
            delay = max(1.0, self._manager.proof_submission_interval)

    def _reconcile_sub_chain(self, name: str, chain: SubChain) -> SubChainReconciliation:
        stored = self._check(
            name, lambda: self._check_stored_blocks(chain, chain.ordering_service.storage_handler.storage)
        )
        local = self._check(name, lambda: self._check_main_chain(chain))
        witness = self._witness
        intact = "mismatch" not in {stored["status"], local["status"]}
        return {
            "stored_blocks": stored,
            "main_chain": local,
            "witness": (
                None if witness is None
                else self._check(name, lambda: self._check_witness(chain, witness, may_anchor=intact))
            ),
        }

    @staticmethod
    def _check(name: str, check: Callable[[], CheckResult]) -> CheckResult:
        try:
            result: CheckResult = check()
        except Exception as exc:
            result = _result("unverified", str(exc) or type(exc).__name__)
        if result["status"] == "mismatch":
            logger.error("Ledger reconciliation mismatch on %s: %s", name, result["detail"])
        elif result["status"] == "unverified":
            logger.warning("Ledger reconciliation could not verify %s: %s", name, result["detail"])
        return result

    def _check_stored_blocks(self, chain: Blockchain, storage: object) -> CheckResult:
        if not isinstance(storage, LedgerStorage):
            return _result("pending", "No durable storage is configured")
        blocks = list(chain.chain)
        start: int = self._stored_cursors.get(chain.name, 0)
        if start >= len(blocks):
            start = 0
        for block in blocks[start:start + _STORED_BLOCKS_PER_RUN]:
            stored = storage.get_block_by_index(block.index, chain.name)
            if stored is None and len(blocks) == 1:
                return _result("pending", "No block has been stored yet")
            try:
                intact: bool = (
                    stored is not None
                    and _block_from_dict(stored, chain.trusted_public_keys).hash == block.hash
                )
            except (KeyError, TypeError, ValueError):
                intact = False
            if not intact:
                self._stored_cursors[chain.name] = block.index
                return _result("mismatch", f"Stored block {block.index} differs from the running ledger")
        self._stored_cursors[chain.name] = start + _STORED_BLOCKS_PER_RUN
        return _result("matched")

    def _check_main_chain(self, chain: SubChain) -> CheckResult:
        main_chain = self._manager.main_chain
        height = len(main_chain.chain)
        anchored = main_chain.anchored_hashes(chain.name, self._proof_cursors.get(chain.name, 0))
        different = _first_difference(chain, anchored)
        if different is not None:
            return _result("mismatch", f"Block {different} differs from the proof on {main_chain.name}")
        self._proof_cursors[chain.name] = height
        receipt = main_chain.latest_proof_receipt(chain.name)
        anchored_index = receipt.get("latest_block_index") if receipt is not None else None
        if not isinstance(anchored_index, int):
            return _result("pending", f"No proof on {main_chain.name} yet")
        if has_unanchored_events(chain, anchored_index):
            return _result("pending", f"Events after block {anchored_index} are not anchored yet")
        return _result("matched")

    @staticmethod
    def _check_witness(chain: SubChain, witness: RemoteMainChainClient, *, may_anchor: bool) -> CheckResult:
        saved = load_anchor_receipt(chain.name)
        receipt = witness.fetch_latest(chain.name)
        if saved is not None and (receipt is None or receipt["block_index"] < saved["block_index"]):
            return _result("mismatch", f"Witness no longer holds the proof for block {saved['block_index']}")
        if receipt is not None:
            index = receipt["block_index"]
            if _first_difference(chain, {index: receipt["proof_hash"]}) is not None:
                return _result("mismatch", f"Block {index} differs from the proof held by the witness")
            if not has_unanchored_events(chain, index):
                return _result("matched")
        if not may_anchor:
            return _result("pending", "Anchoring is paused until the local mismatch is resolved")
        try:
            anchored = chain.anchor_to_witness(witness)
        except RemoteAnchorError as exc:
            return _result("unverified", f"Witness rejected the anchor: {exc}")
        return _result("matched") if anchored else _result("pending", "No block can be anchored yet")
