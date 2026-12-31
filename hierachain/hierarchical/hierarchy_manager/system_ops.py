"""System-wide consistency checks and maintenance behavior for :class:`HierarchyManager`."""

import logging
import os
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from typing import Literal, TypedDict

from hierachain.core.block import Block
from hierachain.hierarchical.hierarchy_manager.contracts import HierarchyHost
from hierachain.hierarchical.hierarchy_manager.organization import _trace_entity_history
from hierachain.hierarchical.hierarchy_manager.validation import (
    CrossChainConsistency,
    _validate_cross_chain_consistency,
)

logger = logging.getLogger(__name__)

_SHARED_POOL = ThreadPoolExecutor(max_workers=os.cpu_count() or 4)


class ProofSubmissionMaintenance(TypedDict):
    operation: Literal["proof_submission"]
    results: dict[str, bool]


class MainChainFinalizationMaintenance(TypedDict):
    operation: Literal["main_chain_finalization"]
    result: Block


class MaintenanceResults(TypedDict):
    timestamp: float
    operations: list[ProofSubmissionMaintenance | MainChainFinalizationMaintenance]


@contextmanager
def _shared_pool(max_workers: int | None = None) -> Iterator[ThreadPoolExecutor]:
    if max_workers and max_workers != getattr(_SHARED_POOL, "_max_workers", None):
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            yield pool
    else:
        yield _SHARED_POOL


class SystemOperationsMixin(HierarchyHost):
    """Proof batching, consistency checks and maintenance operations."""

    def trace_entity_across_chains(
        self, entity_id: str
    ) -> dict[str, list[dict[str, object]]]:
        return _trace_entity_history(self.sub_chains, entity_id)

    def submit_all_proofs(self) -> dict[str, bool]:
        names = list(self.sub_chains.keys())
        results: dict[str, bool] = {}

        with _shared_pool(max_workers=min(len(names), 8)) as pool:
            futures = {
                pool.submit(self.submit_proof_to_main_chain, name): name
                for name in names
            }
            for future in as_completed(futures):
                name = futures[future]
                try:
                    results[name] = future.result()
                except Exception as e:
                    logger.error("Proof submission failed for %s: %s", name, e)
                    results[name] = False

        return results

    def finalize_main_chain_block(self) -> Block | None:
        if hasattr(self.main_chain, "finalize_block"):
            return self.main_chain.finalize_block()
        return None

    def configure_auto_proof_submission(
        self, enabled: bool, interval: float = 60.0
    ) -> None:
        self.auto_proof_submission = enabled
        self.proof_submission_interval = int(interval)

        for sub_chain in self.sub_chains.values():
            sub_chain.auto_proof_submission = enabled
            sub_chain.proof_submission_interval = interval

    def execute_system_maintenance(self) -> MaintenanceResults:
        maintenance_results: MaintenanceResults = {
            "timestamp": time.time(), "operations": []
        }
        operations = maintenance_results["operations"]

        proof_results = self.submit_all_proofs()
        operations.append({"operation": "proof_submission", "results": proof_results})

        main_chain_result = self.finalize_main_chain_block()
        if main_chain_result:
            operations.append(
                {"operation": "main_chain_finalization", "result": main_chain_result}
            )

        return maintenance_results

    def validate_cross_chain_consistency(self) -> CrossChainConsistency:
        return _validate_cross_chain_consistency(self)
