"""An authenticated API over a real, SQLite-backed hierarchy."""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from hierachain.adapters.database.sqlite_adapter import SQLiteAdapter
from hierachain.api.ledger.depds import get_hierarchy_manager
from hierachain.hierarchical.hierarchy_manager import HierarchyManager
from hierachain.security.key_manager import KeyManager
from hierachain.security.verify.api_key_verifier import APIKeyVerifier


class ApiSession:
    def __init__(self, manager: HierarchyManager, client: TestClient, keys: KeyManager) -> None:
        self.manager: HierarchyManager = manager
        self._client: TestClient = client
        self._keys: KeyManager = keys
        self._user_keys: dict[str, str] = {}

    def call(self, user_id: str, method: str, path: str, body: object = None) -> httpx.Response:
        if user_id not in self._user_keys:
            self._user_keys[user_id] = self._keys.create_key(user_id=user_id, permissions=["all"])
        return self._client.request(method, path, json=body, headers={"x-api-key": self._user_keys[user_id]})


@contextmanager
def api_session(directory: Path, monkeypatch: pytest.MonkeyPatch, *routers: APIRouter) -> Iterator[ApiSession]:
    monkeypatch.chdir(directory)
    monkeypatch.setenv("HRC_PRIVATE_COLLECTION_KEY", "83" * 32)
    monkeypatch.setattr(
        HierarchyManager, "_create_storage", staticmethod(lambda: SQLiteAdapter(str(directory / "api.sqlite"))),
    )
    keys = KeyManager()
    verifier = APIKeyVerifier(
        {"enabled": True, "key_location": "header", "key_name": "x-api-key", "cache_ttl": 0}
    )
    verifier.key_manager = keys
    manager = HierarchyManager()
    app = FastAPI()
    app.state.auth_verifier = verifier
    app.dependency_overrides[get_hierarchy_manager] = lambda: manager
    for router in routers:
        app.include_router(router)
    try:
        with TestClient(app) as client:
            yield ApiSession(manager, client, keys)
    finally:
        manager.close()
