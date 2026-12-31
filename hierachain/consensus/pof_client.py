import json
import logging
import os
import threading
import time
from collections import defaultdict
from collections.abc import Callable, Mapping
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from typing import Protocol, TypeVar
from urllib.parse import urlparse

import httpx

from hierachain.config.settings import get_settings
from hierachain.consensus.pof_config import validators_from_env

logger = logging.getLogger(__name__)

_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_REQUEST_TIMEOUT_SECONDS = 3.0
_REPLY_TIMEOUT_SECONDS = 5.0
_MAX_REPLY_BYTES = 16 * 1024 * 1024
_MAX_OPEN_REQUESTS = 8

_Accepted = TypeVar("_Accepted")


class FederationPeers(Protocol):
    def ask(
        self, path: str, body: Mapping[str, object],
        accept: Callable[[str, Mapping[str, object]], _Accepted | None],
        enough: int | None = None,
    ) -> dict[str, _Accepted]:
        ...

    def ask_one(self, leader_id: str, path: str, body: Mapping[str, object]) -> Mapping[str, object] | None:
        ...


def _is_http_non_loopback(base_url: str) -> bool:
    parsed = urlparse(base_url)
    if parsed.scheme.lower() != "http":
        return False
    return (parsed.hostname or "").lower() not in _LOOPBACK_HOSTS


def _tls_verify() -> bool | str:
    configured = os.getenv("HRC_POF_TLS_CA_FILE", "").strip()
    return configured or True


class HttpFederationPeers:
    def __init__(self, own_leader_id: Callable[[], str | None]) -> None:
        self._own_leader_id: Callable[[], str | None] = own_leader_id
        self._open_requests: defaultdict[str, threading.Semaphore] = defaultdict(
            lambda: threading.Semaphore(_MAX_OPEN_REQUESTS)
        )

    def _endpoints(self) -> dict[str, tuple[str, str]]:
        own_id = self._own_leader_id()
        fallback_token = get_settings().POF_TRANSPORT_TOKEN
        endpoints: dict[str, tuple[str, str]] = {}
        for leader_id, entry in sorted(validators_from_env().items()):
            base_url = entry.get("base_url", "")
            if leader_id == own_id or not base_url:
                continue
            if _is_http_non_loopback(base_url):
                logger.warning("PoF peer %s skipped over non-loopback HTTP", leader_id)
                continue
            endpoints[leader_id] = (base_url.rstrip("/"), entry.get("transport_token", "") or fallback_token)
        return endpoints

    def ask(
        self, path: str, body: Mapping[str, object],
        accept: Callable[[str, Mapping[str, object]], _Accepted | None],
        enough: int | None = None,
    ) -> dict[str, _Accepted]:
        return self._ask(self._endpoints(), path, body, accept, enough)

    def ask_one(self, leader_id: str, path: str, body: Mapping[str, object]) -> Mapping[str, object] | None:
        endpoint = self._endpoints().get(leader_id)
        if endpoint is None:
            return None
        return self._ask({leader_id: endpoint}, path, body, lambda _leader_id, reply: reply).get(leader_id)

    def _ask(
        self, endpoints: Mapping[str, tuple[str, str]], path: str, body: Mapping[str, object],
        accept: Callable[[str, Mapping[str, object]], _Accepted | None],
        enough: int | None = None,
    ) -> dict[str, _Accepted]:
        accepted: dict[str, _Accepted] = {}
        if not endpoints:
            return accepted
        executor = ThreadPoolExecutor(max_workers=len(endpoints), thread_name_prefix="pof-peer")
        try:
            requests: dict[Future[Mapping[str, object] | None], str] = {
                executor.submit(
                    self._post, leader_id, url, token, path, body, self._open_requests[leader_id]
                ): leader_id
                for leader_id, (url, token) in endpoints.items()
            }
            for request in as_completed(requests, timeout=_REPLY_TIMEOUT_SECONDS):
                reply = request.result()
                value = None if reply is None else accept(requests[request], reply)
                if value is not None:
                    accepted[requests[request]] = value
                if enough is not None and len(accepted) >= enough:
                    break
        except TimeoutError:
            logger.warning("PoF %s stopped waiting for slow peers", path)
        finally:
            executor.shutdown(wait=False, cancel_futures=True)
        return accepted

    @staticmethod
    def _post(
        leader_id: str, base_url: str, token: str, path: str, body: Mapping[str, object],
        open_requests: threading.Semaphore,
    ) -> Mapping[str, object] | None:
        if not open_requests.acquire(blocking=False):
            logger.warning("PoF %s request to %s skipped: earlier requests are still open", path, leader_id)
            return None
        deadline = time.monotonic() + _REPLY_TIMEOUT_SECONDS
        reply: bytearray = bytearray()
        try:
            with httpx.stream(
                "POST",
                f"{base_url}/internal/pof/{path}",
                json=body,
                headers={"X-PoF-Token": token},
                timeout=_REQUEST_TIMEOUT_SECONDS,
                verify=_tls_verify(),
            ) as response:
                if response.status_code != 200:
                    logger.warning(
                        "PoF %s request to %s was refused with HTTP %s", path, leader_id, response.status_code
                    )
                    return None
                for chunk in response.iter_bytes():
                    reply += chunk
                    if len(reply) > _MAX_REPLY_BYTES or time.monotonic() > deadline:
                        logger.warning("PoF %s reply from %s is too large or too slow", path, leader_id)
                        return None
        except httpx.RequestError as exc:
            logger.warning("PoF %s request to %s failed: %s", path, leader_id, exc)
            return None
        finally:
            open_requests.release()
        try:
            payload: object = json.loads(reply)
        except ValueError:
            payload = None
        if not isinstance(payload, dict):
            logger.warning("PoF %s reply from %s is not a JSON object", path, leader_id)
            return None
        return payload
