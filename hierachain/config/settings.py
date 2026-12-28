"""
Configuration settings for HieraChain Ledger

Settings are instance-based: environment values are read when a Settings
instance is constructed, not captured at import time. ``get_settings()``
caches one instance per environment name, and the module-level ``settings``
proxy resolves through ``get_settings()`` on every access so environment
changes made before a resolution are honoured.
"""

import os
from pathlib import Path
from typing import TypedDict, cast

from dotenv import load_dotenv

from hierachain.config.storage import DEFAULT_POSTGRES_URL, resolve_storage, storage_backend_from_url
from hierachain.config.version import VERSION, get_version


class BruteForceConfig(TypedDict, total=False):
    max_failures: int
    lockout_duration: int
    tracking_window: int
    storage_backend: str
    storage_path: str
    redis_url: str | None


class AuthConfig(TypedDict, total=False):
    enabled: bool
    key_location: str
    key_name: str
    cache_ttl: int
    revocation_check: str
    brute_force: BruteForceConfig


class APIConfig(TypedDict):
    version: str
    host: str
    port: int
    trusted_proxies: str


class CORSConfig(TypedDict):
    allow_origins: list[str]
    allow_credentials: bool
    allow_methods: list[str]
    allow_headers: list[str]


def _configured_database_url() -> str:
    """Return the first nonblank database URL explicitly set by the operator."""
    return (
        (os.getenv("DATABASE_URL") or "").strip()
        or (os.getenv("HRC_DATABASE_URL") or "").strip()
    )


def _first_nonblank_environment_value(*names: str, default: str = "") -> str:
    """Return the first nonblank configured environment value."""
    for name in names:
        value = os.getenv(name)
        if value is not None and value.strip():
            return value.strip()
    return default


def _environment_csv(*names: str) -> list[str]:
    """Read the first configured comma-separated environment value."""
    value = _first_nonblank_environment_value(*names)
    return [item.strip() for item in value.split(",") if item.strip()]


def _current_env_name() -> str:
    env = (
        (os.getenv("HRC_ENV") or "").strip()
        or (os.getenv("ENV") or "").strip()
    ).lower()
    if env in ("production", "prod", "product"):
        return "production"
    if env in ("development", "dev"):
        return "development"
    if env in ("test", "testing"):
        return "test"
    if not env:
        return "development"
    raise ValueError(f"Unsupported HRC_ENV/ENV value: {env!r}")


_DOTENV_LOADED: bool = False


class Settings:
    """Ledger configuration settings, read from the environment at construction."""

    def __init__(self) -> None:
        global _DOTENV_LOADED
        if not _DOTENV_LOADED:
            load_dotenv(Path(os.getenv("HRC_ENV_FILE", ".env")))
            _DOTENV_LOADED = True

        source = os.getenv("HRC_MASTER_KEY_SOURCE", "").strip().lower()
        unsupported: list[str] = []
        if source and source != "env":
            unsupported.append("HRC_MASTER_KEY_SOURCE")
        if os.getenv("HRC_MASTER_KEY_FILE", "").strip():
            unsupported.append("HRC_MASTER_KEY_FILE")
        if unsupported:
            names = ", ".join(unsupported)
            raise ValueError(
                f"Unsupported master-key configuration ({names}); "
                "the runtime does not provide a master-key source"
            )

        self.VERSION: str = get_version(VERSION)
        self.Ledger_NAME: str = "HieraChain"
        self.NODE_ID: str = _first_nonblank_environment_value(
            "HRC_NODE_ID", "NODE_ID", default="default-node"
        )

        self.MAINCHAIN_CONSENSUS: str = os.getenv(
            "HRC_MAINCHAIN_CONSENSUS",
            os.getenv("HRC_CONSENSUS_TYPE", "proof_of_authority"),
        )
        self.CONSENSUS_TYPE: str = self.MAINCHAIN_CONSENSUS
        self.BLOCK_INTERVAL: float = float(os.getenv("HRC_BLOCK_INTERVAL", "0.0"))
        self.DEFAULT_STORAGE_BACKEND: str = "postgres"
        self.EVENT_POOL_MAX_SIZE: int = int(os.getenv("HRC_EVENT_POOL_MAX_SIZE", "10000"))

        self.AUTH_ENABLED: bool = os.getenv("HRC_AUTH_ENABLED", "false").lower() == "true"
        self.API_KEY_LOCATION: str = os.getenv("HRC_API_KEY_LOCATION", "header")
        self.API_KEY_NAME: str = os.getenv("HRC_API_KEY_NAME", "X-API-Key")
        self.AUTH_BRUTE_FORCE_MAX_FAILURES: int = int(os.getenv("HRC_BF_MAX_FAILURES", "5"))
        self.AUTH_BRUTE_FORCE_LOCKOUT_SECONDS: int = int(
            os.getenv("HRC_BF_LOCKOUT_SECONDS", "900")
        )
        self.AUTH_BRUTE_FORCE_WINDOW_SECONDS: int = int(os.getenv("HRC_BF_WINDOW_SECONDS", "300"))
        self.AUTH_STATE_REDIS_URL: str = os.getenv("HRC_AUTH_STATE_REDIS_URL", "").strip()
        self.API_KEY_REVOCATIONS_DB: str = os.getenv(
            "HRC_API_KEY_REVOCATIONS_DB", "data/api_key_revocations.sqlite3"
        )
        self.API_STATE_DB: str = os.getenv("HRC_API_STATE_DB", "").strip()
        self.CROSS_CHAIN_TRANSACTION_TTL_SECONDS: int = int(
            os.getenv("HRC_2PC_TTL_SECONDS", "86400")
        )
        self.FEDERATION_CHANNEL: str = os.getenv("HRC_FEDERATION_CHANNEL", "").strip()

        self.VALIDATOR_IDENTITY_PATH: str = os.getenv(
            "HRC_VALIDATOR_IDENTITY", "validator_key.json"
        )
        self.BLOCK_TRUSTED_KEYS_FILE: str = os.getenv("HRC_BLOCK_TRUSTED_KEYS_FILE", "")

        self.CORS_ALLOW_ALL: bool = os.getenv("HRC_CORS_ALLOW_ALL", "true").lower() == "true"
        self.CORS_ORIGINS: list[str] = (
            os.getenv("HRC_CORS_ORIGINS", "").split(",")
            if os.getenv("HRC_CORS_ORIGINS")
            else []
        )
        self.CORS_ALLOW_METHODS: list[str] = ["*"]
        self.CORS_ALLOW_HEADERS: list[str] = ["*"]

        self.RATE_LIMIT_ENABLED: bool = os.getenv("HRC_RATE_LIMIT", "false").lower() == "true"
        self.RATE_LIMIT_REQUESTS_PER_MINUTE: int = int(os.getenv("HRC_RATE_LIMIT_RPM", "100"))
        self.RATE_LIMIT_BACKEND: str = os.getenv("HRC_RATE_LIMIT_BACKEND", "memory")

        self.API_VERSION: str = "ledger"
        self.API_HOST: str = os.getenv("HRC_API_HOST", "localhost")
        self.API_PORT: int = int(os.getenv("HRC_API_PORT", "2661"))
        self.TRUSTED_PROXIES: str = os.getenv("HRC_TRUSTED_PROXIES", "127.0.0.1")
        self.CLI_CONFIG_FILE: str = "data/config.yaml"

        self._initial_database_url: str = _configured_database_url() or DEFAULT_POSTGRES_URL
        self.DATABASE_URL: str = self._initial_database_url

        self.REDIS_HOST: str = _first_nonblank_environment_value(
            "HRC_REDIS_HOST", "REDIS_HOST", default="localhost"
        )
        self.REDIS_PORT: int = int(
            _first_nonblank_environment_value("HRC_REDIS_PORT", "REDIS_PORT", default="6379")
        )
        self.REDIS_DB: int = int(os.getenv("REDIS_DB", "0"))

        self.LOG_LEVEL: str = os.getenv("LOG_LEVEL", "INFO")
        self.LOG_SQL_DETAIL: bool = os.getenv("HRC_LOG_SQL_DETAIL", "false").lower() == "true"

        self.IPFS_ENABLED: bool = os.getenv("HRC_IPFS_ENABLED", "false").lower() == "true"

        self.ENABLE_ZK_PROOFS: bool = os.getenv("HRC_ENABLE_ZK_PROOFS", "false").lower() == "true"
        self.ZK_MODE: str = os.getenv("HRC_ZK_MODE", "mock")
        self.ZK_VERIFICATION_KEY_PATH: str = os.getenv("HRC_ZK_VERIFICATION_KEY", "")
        self.ZK_PROVING_KEY_PATH: str = os.getenv("HRC_ZK_PROVING_KEY", "")
        self.ZK_CIRCUIT_PATH: str = os.getenv("HRC_ZK_CIRCUIT", "")
        self.ZK_PROOF_REQUIRED_FOR_MAINCHAIN: bool = (
            os.getenv("HRC_ZK_REQUIRED_MAINCHAIN", "false").lower() == "true"
        )
        self.AUTO_PROOF_SUBMISSION: bool = (
            os.getenv("HRC_AUTO_PROOF_SUBMISSION", "false").lower() == "true"
        )

        self.CROSS_LEVEL_SYNC_ENABLED: bool = (
            os.getenv("HRC_CROSS_LEVEL_SYNC", "true").lower() == "true"
        )
        self.SNAPSHOT_INTERVAL_BLOCKS: int = int(
            os.getenv("HRC_SNAPSHOT_INTERVAL_BLOCKS", "1000")
        )
        self.POF_TRANSPORT_TOKEN: str = os.getenv("HRC_POF_TRANSPORT_TOKEN", "")
        self.POF_ALLOW_LEGACY_SIGNATURES: bool = (
            os.getenv("HRC_POF_ALLOW_LEGACY_SIGNATURES", "false").lower() == "true"
        )
        self.REMOTE_MAINCHAIN_URL: str = os.getenv("HRC_REMOTE_MAINCHAIN_URL", "").strip()
        self.REMOTE_MAINCHAIN_API_KEY: str = os.getenv("HRC_REMOTE_MAINCHAIN_API_KEY", "")

    @property
    def PRIVATE_COLLECTION_KEY(self) -> str:  # noqa: N802 - settings naming convention
        """Private-collection master key, read from the environment on each access."""
        return os.getenv("HRC_PRIVATE_COLLECTION_KEY", "").strip()

    @property
    def env(self) -> str:
        """Auto-detect environment from environment variable."""
        return _current_env_name()

    @property
    def STORAGE_BACKEND(self) -> str:
        backend = (os.getenv("HRC_STORAGE_BACKEND") or "").strip().lower()
        if backend:
            if backend not in {"memory", "redis", "sqlite", "postgres", "postgresql"}:
                raise ValueError(f"Unsupported HRC_STORAGE_BACKEND value: {backend!r}")
            return backend
        database_url: str = self.DATABASE_URL
        if database_url == self._initial_database_url:
            database_url = _configured_database_url()
        return storage_backend_from_url(database_url) or self.DEFAULT_STORAGE_BACKEND

    def get_ledger_storage(self) -> tuple[str, str]:
        backend = self.STORAGE_BACKEND
        configured_url = _configured_database_url()
        database_url: str = self.DATABASE_URL
        if configured_url and database_url == self._initial_database_url:
            database_url = configured_url
        if backend == "sqlite" and not configured_url and database_url == DEFAULT_POSTGRES_URL:
            database_url = ""
        return resolve_storage(backend, database_url)

    @property
    def PROOF_SUBMISSION_INTERVAL(self) -> int:
        interval = int(os.getenv("HRC_PROOF_SUBMISSION_INTERVAL", "60"))
        if interval <= 0:
            raise ValueError("HRC_PROOF_SUBMISSION_INTERVAL must be positive")
        return interval

    def get_api_config(self) -> APIConfig:
        """Get API configuration"""
        return {
            "version": self.API_VERSION,
            "host": self.API_HOST,
            "port": self.API_PORT,
            "trusted_proxies": self.TRUSTED_PROXIES,
        }

    def get_auth_config(self) -> AuthConfig:
        """Get authentication configuration"""
        lockout_backend = (
            "redis" if self.AUTH_STATE_REDIS_URL else
            "sqlite" if self.env == "production" else "file"
        )
        return {
            "enabled": self.AUTH_ENABLED,
            "key_location": self.API_KEY_LOCATION,
            "key_name": self.API_KEY_NAME,
            "brute_force": {
                "max_failures": self.AUTH_BRUTE_FORCE_MAX_FAILURES,
                "lockout_duration": self.AUTH_BRUTE_FORCE_LOCKOUT_SECONDS,
                "tracking_window": self.AUTH_BRUTE_FORCE_WINDOW_SECONDS,
                "storage_backend": lockout_backend,
                "storage_path": (
                    self.API_KEY_REVOCATIONS_DB if lockout_backend == "sqlite" else "data/brute_force"
                ),
                "redis_url": self.AUTH_STATE_REDIS_URL or None,
            },
        }

    def get_cors_config(self) -> CORSConfig:
        """
        Get CORS middleware configuration based on current settings.
        
        When CORS_ALLOW_ALL is True, uses wildcard origins with credentials
        disabled (CORS spec forbids allow_origins=['*'] with credentials).
        When CORS_ALLOW_ALL is False, uses explicit origins with credentials.
        """
        if self.CORS_ALLOW_ALL:
            return {
                "allow_origins": ["*"],
                "allow_credentials": False,
                "allow_methods": self.CORS_ALLOW_METHODS,
                "allow_headers": self.CORS_ALLOW_HEADERS,
            }
        return {
            "allow_origins": self.CORS_ORIGINS if self.CORS_ORIGINS else [],
            "allow_credentials": True,
            "allow_methods": self.CORS_ALLOW_METHODS,
            "allow_headers": self.CORS_ALLOW_HEADERS,
        }


class DevelopmentSettings(Settings):
    """Development environment settings"""

    def __init__(self) -> None:
        super().__init__()
        self.LOG_LEVEL: str = "DEBUG"
        self.API_HOST: str = os.getenv("HRC_API_HOST", "localhost")


class ProductionSettings(Settings):
    """Production environment settings - Security hardened by default"""

    def __init__(self) -> None:
        super().__init__()
        self.LOG_LEVEL: str = "WARNING"
        self.API_HOST: str = os.getenv("HRC_API_HOST", "127.0.0.1")
        self.DEFAULT_STORAGE_BACKEND: str = "postgres"
        self.AUTH_ENABLED: bool = True
        self.CORS_ALLOW_ALL: bool = False
        self.CORS_ORIGINS: list[str] = (
            os.getenv("HRC_CORS_ORIGINS", "").split(",")
            if os.getenv("HRC_CORS_ORIGINS")
            else []
        )
        self.CORS_ALLOW_METHODS: list[str] = ["GET", "POST", "PUT", "DELETE", "OPTIONS"]
        self.CORS_ALLOW_HEADERS: list[str] = [
            "Authorization", "Content-Type", "X-API-Key", "X-Request-ID"
        ]
        self.RATE_LIMIT_ENABLED: bool = os.getenv("HRC_RATE_LIMIT", "true").lower() == "true"
        self.RATE_LIMIT_REQUESTS_PER_MINUTE: int = int(os.getenv("HRC_RATE_LIMIT_RPM", "100"))
        self.LOG_SQL_DETAIL: bool = False


class TestingSettings(Settings):
    """Testing environment settings"""

    def __init__(self) -> None:
        super().__init__()
        self.LOG_LEVEL: str = "DEBUG"
        self.DEFAULT_STORAGE_BACKEND: str = "memory"


_SETTINGS_CACHE: dict[str, Settings] = {}


def _get_or_create(env: str) -> Settings:
    cached = _SETTINGS_CACHE.get(env)
    if cached is not None:
        return cached
    if env == "production":
        instance: Settings = ProductionSettings()
    elif env == "test":
        instance = TestingSettings()
    else:
        instance = DevelopmentSettings()
    _SETTINGS_CACHE[env] = instance
    return instance


def get_settings() -> Settings:
    """Get the cached settings instance for the current environment."""
    env = _current_env_name()
    if env == "production" and os.getenv("HRC_AUTH_ENABLED", "true").strip().lower() != "true":
        raise ValueError("Production requires HRC_AUTH_ENABLED=true")
    return _get_or_create(env)


def validate_ledger_runtime(configuration: Settings, consensus_type: str) -> None:
    if consensus_type not in {"proof_of_authority", "proof_of_federation"}:
        raise ValueError(f"Unsupported consensus type: {consensus_type!r}")
    if configuration.env != "production":
        return
    if consensus_type == "proof_of_federation":
        raise RuntimeError(
            "proof_of_federation block production is experimental and unavailable in production; "
            "use proof_of_authority"
        )
    if configuration.ENABLE_ZK_PROOFS or configuration.ZK_PROOF_REQUIRED_FOR_MAINCHAIN:
        raise RuntimeError("Production ZK proving and verification are unavailable")
    if configuration.STORAGE_BACKEND == "memory":
        raise RuntimeError("Production ledger runtime requires durable storage, not memory")


class _SettingsProxy:
    """Resolve ``settings`` attributes through the per-environment cache.

    The proxy deliberately bypasses the production auth gate in
    ``get_settings()``: that gate guards server startup, while library
    consumers of the singleton (identity loading, certifier flags) must not
    fail on it mid-process.
    """

    def _resolve(self) -> Settings:
        return _get_or_create(_current_env_name())

    def __getattr__(self, name: str) -> object:
        return getattr(self._resolve(), name)

    def __setattr__(self, name: str, value: object) -> None:
        setattr(self._resolve(), name, value)

    def __repr__(self) -> str:
        return repr(self._resolve())


settings = cast(Settings, _SettingsProxy())
