from dataclasses import asdict

from fastapi import APIRouter

from app.providers.registry import list_models, load_models, provider_status

router = APIRouter()


@router.get("/models")
async def models(kind: str | None = None):
    return [asdict(model) for model in await list_models(kind)]


@router.get("/models/status")
async def models_status():
    await load_models()
    return provider_status()
