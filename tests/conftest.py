"""
Pytest configuration for HieraChain project.

Ensures project root is on sys.path so test imports like `import api`, `import core`,
`import hierarchical` resolve correctly during test collection.
"""

import json
import os
from collections.abc import Iterator

os.environ.setdefault("HRC_ENV", "test")
if os.getenv("HRC_ENV", "").lower() in ("test", "testing"):
    os.environ.setdefault("HRC_AUTH_ENABLED", "false")
    os.environ.setdefault("HRC_API_HOST", "127.0.0.1")
import atexit
import shutil
import sys
import threading
import uuid
from pathlib import Path
from typing import TypedDict

import pytest

from hierachain.config.settings import Settings, get_settings, settings
from hierachain.core.cryptographic import KeyPair

_TESTS_DIR = os.path.dirname(__file__)
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)

_PROJECT_ROOT = os.path.abspath(os.path.join(_TESTS_DIR, os.pardir))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from tests.support.clock import ManualClock  # noqa: E402
from tests.support.infra import (  # noqa: E402
    cleanup_container,
    create_temp_postgres_db,
    drop_postgres_db,
    ensure_durable_redis,
    resolve_postgres_base_url,
)


class InfrastructureState(TypedDict, total=False):
    done: bool
    pg_base: str
    shared_redis: str
    ledger_redis: str


_infra_state: InfrastructureState = {}


def _provision_test_infrastructure() -> None:
    if _infra_state.get("done"):
        return
    _infra_state["done"] = True

    pg_base = resolve_postgres_base_url()
    if pg_base:
        _infra_state["pg_base"] = pg_base
        os.environ.setdefault("HRC_P2_TEST_POSTGRES_URL", pg_base)

    if not os.getenv("HRC_P2_TEST_REDIS_URL") or not os.getenv("HRC_TEST_REDIS_PORT"):
        shared_redis = ensure_durable_redis("hrc-test-redis-shared")
        if shared_redis:
            url, port, name = shared_redis
            _infra_state["shared_redis"] = name
            os.environ.setdefault("HRC_P2_TEST_REDIS_URL", url)
            os.environ.setdefault("HRC_TEST_REDIS_PORT", str(port))

    if not os.getenv("HRC_REDIS_LEDGER_TEST_URL") or not os.getenv(
        "HRC_REDIS_LEDGER_TEST_CONTAINER"
    ):
        ledger_redis = ensure_durable_redis(f"hrc-ledger-test-{uuid.uuid4().hex[:8]}")
        if ledger_redis:
            url, _, name = ledger_redis
            _infra_state["ledger_redis"] = name
            os.environ.setdefault("HRC_REDIS_LEDGER_TEST_URL", url)
            os.environ.setdefault("HRC_REDIS_LEDGER_TEST_CONTAINER", name)


def _cleanup_test_infrastructure() -> None:
    for key in ("shared_redis", "ledger_redis"):
        name = _infra_state.get(key)
        if isinstance(name, str):
            cleanup_container(name)
            _infra_state.pop(key, None)


atexit.register(_cleanup_test_infrastructure)

_BACKEND_HINTS = (
    "tests/integration",
    "test_live_backends",
    "test_registry_multiworker",
    "test_bulk_storage",
    "test_redis_ledger",
    "test_redis_adapter_integration",
    "test_cli_postgres",
    "test_shared_redis_state",
    "test_block_event_ownership",
)

_CRITICAL_HINTS = (
    "test_ordering_lifecycle",
    "test_ordering_recovery",
    "test_cross_chain_transaction_recovery",
    "test_block_verifier",
    "test_mandatory_block_signatures",
    "test_audit_traceability",
    "test_pof_leader_linking",
)

_RECOVERY_HINTS = (
    "test_ordering_recovery",
    "hierarchy_manager_recovery",
    "subchain_recovery",
    "genesis_recovery",
    "test_recovery.py",
    "test_reliability",
)

_SLOW_HINTS = (
    "test_ordering_service",
    "test_live_backends",
    "test_registry_multiworker",
    "test_fuzzing",
)


def _item_path(item: pytest.Item) -> str:
    path = getattr(item, "path", None)
    return str(path) if path is not None else str(getattr(item, "fspath", ""))


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    paths = " ".join(_item_path(item) for item in items)
    if any(hint in paths for hint in _BACKEND_HINTS):
        _provision_test_infrastructure()
    for item in items:
        path = _item_path(item)
        if "tests/integration" in path:
            item.add_marker(pytest.mark.integration)
        if any(hint in path for hint in _CRITICAL_HINTS):
            item.add_marker(pytest.mark.critical)
        if "tests/unit/security" in path or "zk_mock" in path or "test_zk" in path:
            item.add_marker(pytest.mark.security)
        if any(hint in path for hint in _RECOVERY_HINTS):
            item.add_marker(pytest.mark.recovery)
        if any(hint in path for hint in _SLOW_HINTS):
            item.add_marker(pytest.mark.slow)


def _needs_isolated_postgres_db(node: pytest.Item) -> bool:
    callspec = getattr(node, "callspec", None)
    if callspec and "postgres" in str(callspec.params):
        return True
    path = str(getattr(node, "fspath", ""))
    if "test_live_backends" in path:
        return False
    for marker in (
        "test_bulk_storage",
        "test_cli_postgres",
        "test_block_event_ownership",
        "test_registry_multiworker",
    ):
        if marker in path:
            return True
    return False


@pytest.fixture(autouse=True)
def _isolated_postgres_test_db(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch,
) -> Iterator[None]:
    pg_base = _infra_state.get("pg_base")
    if not isinstance(pg_base, str) or not _needs_isolated_postgres_db(request.node):
        yield
        return
    try:
        db_url, db_name = create_temp_postgres_db(pg_base)
    except Exception:
        yield
        return
    monkeypatch.setenv("HRC_TEST_POSTGRES_URL", db_url)
    try:
        yield
    finally:
        drop_postgres_db(pg_base, db_name)

# Data directory containing journal files
_DATA_DIR = os.path.join(_PROJECT_ROOT, "data")


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--fail-on-skip", action="store_true", help="Fail required backend jobs on skipped tests")


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    if session.config.getoption("--fail-on-skip"):
        reporter = session.config.pluginmanager.getplugin("terminalreporter")
        if reporter is not None and reporter.stats.get("skipped"):
            session.exitstatus = pytest.ExitCode.TESTS_FAILED


@pytest.fixture
def manual_clock(monkeypatch: pytest.MonkeyPatch) -> ManualClock:
    import time

    clock = ManualClock()
    monkeypatch.setattr(time, "time", clock)
    return clock


@pytest.fixture
def isolated_chain_storage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Use per-case SQLite and journals for backend-independent chain tests."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HRC_STORAGE_BACKEND", "sqlite")
    monkeypatch.setattr(settings, "DATABASE_URL", f"sqlite:///{tmp_path / 'main.db'}")


@pytest.fixture
def isolated_api_hierarchy(
    isolated_chain_storage: None, monkeypatch: pytest.MonkeyPatch,
) -> Iterator[None]:
    from hierachain.api.ledger import depds

    monkeypatch.setattr(depds, "_hierarchy_manager", None)
    monkeypatch.setattr(depds, "_entity_tracer", None)
    monkeypatch.setattr(depds, "_hierarchy_retry_at", 0.0)
    try:
        yield
    finally:
        depds.close_hierarchy_manager()


def _remove_data_dir_with_retry(max_retries: int = 3, delay: float = 0.5) -> None:
    """Remove data directory with retry logic for Windows file locks."""
    if not os.path.exists(_DATA_DIR):
        return
    
    for attempt in range(max_retries):
        try:
            shutil.rmtree(_DATA_DIR)
            return
        except PermissionError:
            if attempt < max_retries - 1:
                threading.Event().wait(delay)
            # On last attempt, ignore the error (files will be cleaned next run)
        except OSError:
            # Ignore other errors during cleanup
            return


@pytest.fixture(autouse=True, scope="session")
def clean_journal_data() -> Iterator[None]:
    """Remove journal data at start/end of test session to prevent state pollution."""
    _remove_data_dir_with_retry()
    yield
    # Cleanup after all tests complete (best effort)
    _remove_data_dir_with_retry()


@pytest.fixture(autouse=True, scope="session")
def configured_block_identity(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    """Give test chains a fixed signer and explicit public-key trust source."""
    keypair = KeyPair.generate()
    config_dir = tmp_path_factory.mktemp("block-identity")
    identity_file = config_dir / "identity.json"
    trust_file = config_dir / "trusted.json"
    identity_file.write_text(json.dumps({
        "node_id": "test-node",
        "msp_id": "Test-MSP",
        "signing_key": keypair.private_key,
        "signing_public_key": keypair.public_key,
        "transport_secret_key": "",
        "transport_public_key": "",
    }))
    identity_file.chmod(0o600)
    trust_file.write_text(json.dumps({"test-node": keypair.public_key}))
    previous: dict[str, tuple[str, str]] = {}
    saved_env = {name: os.environ.get(name) for name in ("HRC_ENV", "HRC_AUTH_ENABLED")}
    env_values = (("test", "test"), ("development", "dev"), ("production", "production"))

    def _restore_env() -> None:
        for name, value in saved_env.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value

    try:
        for env_name, env_value in env_values:
            os.environ["HRC_ENV"] = env_value
            os.environ["HRC_AUTH_ENABLED"] = "true"
            instance: Settings = get_settings()
            _restore_env()
            previous[env_name] = (
                instance.VALIDATOR_IDENTITY_PATH,
                instance.BLOCK_TRUSTED_KEYS_FILE,
            )
            instance.VALIDATOR_IDENTITY_PATH = str(identity_file)
            instance.BLOCK_TRUSTED_KEYS_FILE = str(trust_file)
            if env_name != "production":
                instance.AUTH_ENABLED = (
                    (saved_env["HRC_AUTH_ENABLED"] or "").strip().lower() == "true"
                )
        yield
    finally:
        for env_name, env_value in env_values:
            os.environ["HRC_ENV"] = env_value
            os.environ["HRC_AUTH_ENABLED"] = "true"
            instance = get_settings()
            _restore_env()
            previous_identity, previous_trust = previous[env_name]
            instance.VALIDATOR_IDENTITY_PATH = previous_identity
            instance.BLOCK_TRUSTED_KEYS_FILE = previous_trust
            if env_name != "production":
                instance.AUTH_ENABLED = (
                    (saved_env["HRC_AUTH_ENABLED"] or "").strip().lower() == "true"
                )
