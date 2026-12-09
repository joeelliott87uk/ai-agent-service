import time

from app.providers.google_genai_provider import GoogleProvider
from app.providers.openai_provider import OpenAIProvider

CACHE_SECONDS = 600

PROVIDERS = {
    "openai": OpenAIProvider,
    "google": GoogleProvider,
}

_cache = {"models": [], "fetched_at": 0.0}
_instances = {}


def clear_cache():
    _cache["models"] = []
    _cache["fetched_at"] = 0.0
    _instances.clear()


async def load_models():
    is_fresh = time.time() - _cache["fetched_at"] < CACHE_SECONDS
    if _cache["models"] and is_fresh:
        return _cache["models"]

    models = []
    for name, provider_class in PROVIDERS.items():
        try:
            models += await provider_class().list_models()
        except Exception as error:
            print(f"Could not list {name} models: {error}")

    _cache["models"] = models
    _cache["fetched_at"] = time.time()
    return models


async def list_models(kind=None):
    models = await load_models()

    if kind:
        return [model for model in models if model.kind == kind]

    return models


async def find_model(model_id):
    for model in await load_models():
        if model.id == model_id:
            return model
    raise ValueError(f"Unknown model: {model_id}")


async def get_provider(model_id):
    if model_id not in _instances:
        model = await find_model(model_id)

        if model.kind != "chat":
            raise ValueError(f"{model_id} is a {model.kind} model and cannot run an agent")

        _instances[model_id] = PROVIDERS[model.provider](model.id)

    return _instances[model_id]