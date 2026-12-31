"""API business — health-check endpoint."""

import time

from fastapi import APIRouter

router = APIRouter(tags=["HieraChain-business"])


@router.get("/health", response_model=None)
async def health_check() -> dict[str, str | float]:
    return {
        "status": "healthy",
        "version": "business",
        "timestamp": time.time()
    }
