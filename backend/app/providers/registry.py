import asyncio
import logging
import time

from app.providers.anthropic_provider import AnthropicProvider
from app.providers.google_genai_provider import GoogleProvider
from app.providers.openai_provider import OpenAIProvider
from app.providers.sogni_provider import SogniProvider

CACHE_SECONDS = 600
RETRY_SECONDS = 30

log = logging.getLogger(__name__)

from app.providers.own_tools_provider import OwnToolsProvider

PROVIDERS = {
    "openai": OpenAIProvider,
    "google": GoogleProvider,
    "anthropic": AnthropicProvider,
    "sogni": SogniProvider,
    "own-tools": OwnToolsProvider,  # the coding tools the owner is signed in to on this computer, used on their own plan
}

_state = {}
_instances = {}


def _now():
    return time.time()


def forget_models(name):
    """Has one provider's models listed afresh the next time they are asked for."""
    _state.pop(name, None)

    for model_id in [model_id for model_id in _instances if model_id.startswith("your-plan:")]:
        _instances.pop(model_id)


def clear_cache():
    _state.clear()
    _instances.clear()


async def refresh(name, provider_class):
    entry = _state.setdefault(name, {"models": [], "error": None, "next_try": 0.0})

    if _now() < entry["next_try"]:
        return

    try:
        entry["models"] = await provider_class().list_models()
        entry["error"] = None
        entry["next_try"] = _now() + CACHE_SECONDS
    except Exception as error:
        log.warning("Could not list %s models: %s", name, error)
        entry["error"] = str(error)
        entry["next_try"] = _now() + RETRY_SECONDS


async def load_models():
    await asyncio.gather(*(refresh(name, provider_class) for name, provider_class in PROVIDERS.items()))

    return [model for name in PROVIDERS for model in _state[name]["models"]]


def provider_status():
    return {
        name: {"available": _state[name]["error"] is None, "models": len(_state[name]["models"])}
        for name in PROVIDERS
        if name in _state
    }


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

        provider = PROVIDERS[model.provider](model.id)

        if model.context and getattr(provider, "context", None) is None:
            provider.context = model.context  # what the list says the model takes at once, so a run can keep inside it

        _instances[model_id] = provider

    return _instances[model_id]
