"""What a model cannot do itself, the platform does for it, so every agent has every standard tool whatever model it runs on.

A model that cannot search the web, look at a picture or make one borrows that from another model on the same account.
Nothing here names a model or a provider: it goes by what each model on the account says it can do, so a model added
tomorrow is treated the same way as the ones there today."""
from app.providers import registry
from app.runtime import pricing
from app.runtime.capabilities import VISION, WEB_SEARCH

LOOK_PROMPT = (
    "Describe exactly what these pictures show, for someone who cannot see them and has to act on your description. "
    "Take them in order and number them. For a web page or a screen: the layout from top to bottom, every piece of text you can read, the colours, "
    "the spacing, and anything that looks wrong, such as overlapping or cut-off content, a missing image, unreadable text or an empty area. "
    "For a photograph: who and what is in it, the setting, the light and the framing. Say only what is there."
)
NO_EYES = "You cannot see pictures on this model, and no other model on this account can describe them for you, so this one could not be looked at. Go by text instead: read the files, or fetch the page."
NO_SEARCH = "No model on this account can search the web. Add a key for a provider whose models can, or use web_fetch on a page you already know."
NO_IMAGES = "No model on this account can make images. Add a key for a provider with an image model."


def has(provider, ability):
    """Whether a model can do something itself. A model that does not say is taken to be able, because a request it
    cannot serve fails with a clear error, whereas an ability wrongly held back is a tool that silently does less."""
    listed = getattr(provider, "capabilities", None)

    return True if listed is None else ability in listed


async def lender(ability, method):
    """A model on the account that can do what the agent's own cannot. None when there is none."""
    for model in await registry.list_models("chat"):
        if ability in model.capabilities and hasattr(registry.PROVIDERS[model.provider], method):
            return model.id, await registry.get_provider(model.id)

    return None


async def search(provider, query):
    if has(provider, WEB_SEARCH) and hasattr(provider, "search"):
        return await provider.search(query)

    found = await lender(WEB_SEARCH, "search")

    if found is None:
        raise RuntimeError(NO_SEARCH)

    return await found[1].search(query)


async def make_image(provider, prompt):
    """A picture for an agent whose own provider makes none, from whichever image model the account has."""
    if hasattr(provider, "generate_image"):
        return await provider.generate_image(prompt)

    from app.runtime import images  # imported here because images itself builds tools

    found = await images.maker(provider)

    if found is None:
        raise RuntimeError(NO_IMAGES)

    return await found[0].make_image(prompt, model=found[1])


async def describe(pictures, about=""):
    """What the pictures show, in words, from a model that can see. None when no model on the account can."""
    found = await lender(VISION, "complete")

    if found is None:
        return None

    model_id, eyes = found
    reply = await eyes.complete([{"role": "user", "content": f"{LOOK_PROMPT}\n\n{about}".strip(), "images": list(pictures)}], [])
    budget = pricing.current_budget.get()

    if budget is not None and reply.usage:  # the other model's work is on this job's bill, at that model's own price
        prices = pricing.price_for(model_id)
        budget.add_extra("looking", pricing.cost_of(prices or pricing.fallback_price(), reply.usage), prices is None)

    return (reply.message or "").strip() or None


async def in_words(pictures, about=""):
    """The text a model that cannot see is given in place of pictures."""
    seen = await describe(pictures, about)

    return f"You cannot see pictures on this model, so another model looked for you. What it saw:\n\n{seen}" if seen else NO_EYES
