import base64
import random
import time
import uuid
from pathlib import Path

from openai import AsyncOpenAI

from app.providers.openai_provider import IMAGE_MODEL

MEDIA_DIR = Path(__file__).resolve().parents[2] / "media"
HEADSHOT_DIR = MEDIA_DIR / "headshots"
HEADSHOT_DIR.mkdir(parents=True, exist_ok=True)

URL_PREFIX = "/media/headshots/"

NOUNS = {"female": "woman", "male": "man", "non-binary": "androgynous person"}
AGES = ["in their twenties", "in their thirties", "in their forties", "in their fifties"]
HAIR = [
    "short dark hair",
    "curly hair",
    "shoulder-length brown hair",
    "tied-back hair",
    "short grey-streaked hair",
    "wavy auburn hair",
    "a shaved head",
]
BACKGROUNDS = ["soft teal", "warm sand", "muted lavender", "pale grey", "soft green", "dusty rose"]

RANDOM_STYLE = (
    "Photorealistic, head-and-shoulders portrait, centred, friendly natural expression, "
    "soft studio lighting, plain {background} background, no text, no watermark."
)
PROMPT_STYLE = "Head-and-shoulders portrait, centred, square crop, no text, no watermark."


class RateLimiter:
    def __init__(self, limit, window_seconds):
        self.limit = limit
        self.window = window_seconds
        self.hits = {}

    def allow(self, key):
        now = time.time()
        recent = [hit for hit in self.hits.get(key, []) if now - hit < self.window]

        if len(recent) >= self.limit:
            self.hits[key] = recent
            return False

        recent.append(now)
        self.hits[key] = recent
        return True


limiter = RateLimiter(limit=10, window_seconds=3600)


def client_key(request):
    return request.client.host if request.client else "unknown"


def build_random_prompt(name, description, gender, rng=random):
    noun = NOUNS[gender]
    role = description.strip() or "general assistant"

    return (
        f"Photorealistic Portrait of a {noun} {rng.choice(AGES)} with {rng.choice(HAIR)}, "
        f"the face of an AI assistant character named {name}. Role: {role}. "
        + RANDOM_STYLE.format(background=rng.choice(BACKGROUNDS))
    )


def build_user_prompt(prompt):
    return f"{prompt.strip()}. {PROMPT_STYLE}"


async def generate_image(prompt):
    client = AsyncOpenAI()
    result = await client.images.generate(
        model=IMAGE_MODEL,
        prompt=prompt,
        size="1024x1024",
        quality="low",
    )
    return base64.b64decode(result.data[0].b64_json)


def save_headshot(png):
    name = f"{uuid.uuid4()}.png"
    (HEADSHOT_DIR / name).write_bytes(png)
    return URL_PREFIX + name


async def generate_headshot_file(prompt):
    return save_headshot(await generate_image(prompt))


async def random_headshot_url(name, description, gender, key):
    if not limiter.allow(key):
        return ""

    try:
        return await generate_headshot_file(build_random_prompt(name, description, gender))
    except Exception as error:
        print(f"Headshot generation failed: {error}")
        return ""


def remove_headshot_file(url):
    if not url or not url.startswith(URL_PREFIX):
        return

    (HEADSHOT_DIR / Path(url).name).unlink(missing_ok=True)