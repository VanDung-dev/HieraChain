---
title: "Add API Ledger Endpoint"
description: "Steps to add a new endpoint to API Ledger, wire schema/handler, and quick test with curl."
icon: material/plus-network
---

# Add API Ledger Endpoint

## Goal

Step-by-step guide to adding a new endpoint to HieraChain's FastAPI router (Ledger), including Pydantic schema definition, writing a handler, updating the router, and quick testing with `curl`.

## Step 1: Prepare Schema (optional)

* Open `hierachain/api/ledger/schemas.py`.
* Add a Pydantic class if the endpoint needs a new payload, e.g.:

```python
class PingRequest(BaseModel):
    message: str


class PingResponse(BaseModel):
    ok: bool
    echo: str
```

## Step 2: Add Handler in Router

* Create a module next to the existing ones, such as `hierachain/api/ledger/ping.py`, with its own router. If the endpoint belongs to an existing group, add the route to that module instead (`chains.py`, `events.py`, `entities.py`).

```python
from fastapi import APIRouter

from hierachain.api.ledger.schemas import PingRequest, PingResponse

router = APIRouter(tags=["HieraChain"])


@router.post("/ping", response_model=PingResponse)
async def ping(req: PingRequest) -> PingResponse:
    return PingResponse(ok=True, echo=req.message)
```

* Register the router in `hierachain/api/ledger/router.py`, which adds the `/api/ledger` prefix:

```python
from hierachain.api.ledger.ping import router as ping_router

ledger_router.include_router(ping_router)
```

For ledger access, use `Depends(get_hierarchy_manager)` from `hierachain/api/ledger/depds.py`. With authentication enabled, the server checks that every request has a valid key, but not what the key may do: add `Depends(require_chain_read)` or `Depends(require_chain_write)` from `hierachain/api/ledger/access.py` to routes that read or write a Sub-Chain.

## Step 3: Run Server and Quick Test

```bash
python -m hierachain
```

Open `http://localhost:2661/docs` to try on Swagger UI or use `curl`:

```bash
curl -s -X POST http://localhost:2661/api/ledger/ping \
  -H 'Content-Type: application/json' \
  -d '{"message":"hello"}'
```

If API key authentication is enabled (production), add the header per `settings.API_KEY_NAME`:

```bash
-H 'X-API-Key: <your-key>'
```

## Step 4: Documentation Linking

* Describe the endpoint in `docs/en/reference/api-ledger.md` and `docs/vi/reference/api-ledger.md`.
* Add a new page to the navigation in both `zensical.toml` and `zensical.vi.toml`.

## Extension Notes

* Use clear path names, parameters, and response models.
* Handle errors with `HTTPException` (400/404/500) and transparent messages.
* Write tests with `pytest` for the new behavior.

## Related

* API Module: [API](../modules/api.md)
* API Ledger Reference: [API Ledger](../reference/api-ledger.md)
* Config: [Config](../reference/config.md)
