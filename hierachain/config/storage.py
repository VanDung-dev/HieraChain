DEFAULT_POSTGRES_URL = "postgresql://localhost:5432/hierachain"


def storage_backend_from_url(database_url: str) -> str | None:
    scheme, separator, _ = database_url.partition("://")
    if not separator:
        return None
    scheme = scheme.lower()
    if scheme in {"sqlite", "sqlite3"}:
        return "sqlite"
    if scheme in {"postgres", "postgresql", "postgresql+psycopg"}:
        return "postgres"
    return None


def resolve_storage(backend: str | None, database_url: str) -> tuple[str, str]:
    backend = (backend or "").strip().lower()
    if backend == "postgresql":
        backend = "postgres"
    database_url = database_url.strip()
    url_backend = storage_backend_from_url(database_url)
    backend = backend or url_backend or "sqlite"
    if backend == "memory":
        return backend, ":memory:"
    if backend == "redis":
        return backend, database_url
    if backend not in {"sqlite", "postgres"}:
        raise ValueError(f"Unsupported HRC_STORAGE_BACKEND value: {backend!r}")
    if database_url and (
        (backend == "postgres" and url_backend != backend)
        or (backend == "sqlite" and "://" in database_url and url_backend != backend)
    ):
        raise ValueError(f"The database URL is incompatible with ledger storage backend {backend!r}")
    if backend == "postgres":
        return backend, database_url or DEFAULT_POSTGRES_URL
    for prefix in ("sqlite3:///", "sqlite:///", "sqlite3://", "sqlite://"):
        if database_url.lower().startswith(prefix):
            database_url = database_url[len(prefix):]
            break
    return backend, database_url or "hierachain.db"
