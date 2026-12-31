"""API Ledger — health-check and network-ping endpoints."""

import logging
import os
import tempfile
import time
from collections.abc import Mapping

from fastapi import APIRouter, Depends, status
from fastapi.responses import JSONResponse

from hierachain.api.ledger.depds import get_hierarchy_manager
from hierachain.consensus.ordering.types import OrderingStatus
from hierachain.hierarchical.hierarchy_manager import HierarchyManager

router = APIRouter(tags=["HieraChain"])
logger = logging.getLogger(__name__)


@router.get("/health", response_model=None)
async def health_check() -> dict[str, str | float]:
    return {"status": "healthy", "timestamp": time.time()}


def _database_ok(manager: object) -> bool:
    storage = getattr(manager, "storage", None)
    if storage is None:
        return True
    get_connection = getattr(storage, "_get_connection", None)
    if callable(get_connection):
        try:
            with get_connection() as connection:
                connection.execute("SELECT 1")
            return True
        except Exception:
            logger.exception("Ledger storage did not answer the readiness probe")
            return False
    ping = getattr(storage, "ping", None)
    if callable(ping):
        try:
            return bool(ping())
        except Exception:
            logger.exception("Ledger storage did not answer the readiness probe")
            return False
    client = getattr(storage, "client", None)
    client_ping = getattr(client, "ping", None)
    if callable(client_ping):
        try:
            return bool(client_ping())
        except Exception:
            logger.exception("Ledger storage did not answer the readiness probe")
            return False
    return False


def _disk_writable() -> bool:
    try:
        data_dir = os.path.join("data")
        os.makedirs(data_dir, exist_ok=True)
        import shutil

        min_free_mb = float(os.getenv("HRC_MIN_FREE_DISK_MB", "100"))
        if shutil.disk_usage(data_dir).free < int(min_free_mb * 1024 * 1024):
            return False
        with tempfile.NamedTemporaryFile(dir=data_dir, delete=True) as probe:
            probe.write(b"ok")
            probe.flush()
            os.fsync(probe.fileno())
        return True
    except OSError:
        logger.exception("The data directory is not writable")
        return False


def _journal_poisoned(journal: object) -> bool:
    return journal is not None and bool(getattr(journal, "_write_poisoned", False))


def _journals_ok(manager: HierarchyManager) -> bool:
    for chain in manager.get_all_sub_chains().values():
        ordering = getattr(chain, "ordering_service", None)
        if _journal_poisoned(getattr(ordering, "journal", None)):
            return False
    main_chain = getattr(manager, "main_chain", None)
    return not _journal_poisoned(getattr(main_chain, "_journal", None))


@router.get("/ready")
async def readiness_check(
    manager: HierarchyManager = Depends(get_hierarchy_manager),
) -> JSONResponse:
    """Report ready only when database, disk, journals, ordering and registry are healthy."""
    sub_chains: Mapping[str, object] = manager.get_all_sub_chains()
    checks = {
        "database": _database_ok(manager),
        "disk": _disk_writable(),
        "journals": _journals_ok(manager),
        "ordering": all(
            getattr(getattr(chain, "ordering_service", None), "status", None)
            == OrderingStatus.ACTIVE
            for chain in sub_chains.values()
        ),
        "registry": bool(getattr(manager, "_recovery_ready", True)),
    }
    ready = all(checks.values())

    return JSONResponse(
        status_code=status.HTTP_200_OK if ready else status.HTTP_503_SERVICE_UNAVAILABLE,
        content={
            "status": "ready" if ready else "not_ready",
            "timestamp": time.time(),
            "checks": checks,
        },
    )
