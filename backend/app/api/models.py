from dataclasses import asdict

from fastapi import APIRouter

from app.providers.registry import list_models

router = APIRouter()


@router.get("/models")
async def models(kind: str | None = None):
    return [asdict(model) for model in await list_models(kind)]