"""Images made during a job. An agent can make pictures, save them into its project and keep a person or a place the
same from one picture to the next by passing earlier pictures in as references.

How many it may make is agreed, not open-ended. A job starts with a small number it may make without asking, set by the
owner. For more, the agent proposes a number and says what they are for, and the owner approves it once. After that it
makes images freely up to that number. It does not have to use them all, and it can never go past it. The count is
saved with the run, so a resumed job carries on with what is left."""
import asyncio
import base64
import io
import re
from pathlib import Path

from app.providers import registry
from app.runtime import locks, pricing
from app.runtime.types import Tool, ToolResult
from app.tools.workspace_tools import inside

GENERATE_TOOL = "generate_image"
PROPOSE_TOOL = "propose_images"
CHECK_TOOL = "check_images"
CROP_TOOL = "crop_image"
# The shapes an agent can ask for, in plain words, and the proportions each one means
SHAPES = {"wide": "16:9", "landscape": "3:2", "square": "1:1", "portrait": "2:3", "tall": "9:16"}
MAX_CROP_PIXELS = 4096
DEFAULT_MODEL = "gemini-nano-banana-2.1"  # the image model every job uses unless the owner picks another in the settings
MAX_CHECKED = 8  # the most pictures looked at side by side in one go
CHECK_PIXELS = 1024  # pictures are shrunk to this on their longest side before the model looks, which is plenty to compare a face or a room
IMAGE_SECONDS = 180
MAX_REFERENCES = 14  # the most reference pictures one request may carry
MAX_PROPOSED = 500
REFERENCE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}
SAVE_TYPES = {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG", ".webp": "WEBP"}
SELF_PORTRAIT = "Use the person in the first reference photo as the subject. Keep their face, hair and features exactly the same. "


async def maker(chat_provider, wanted=""):
    """What makes the pictures: (provider, model id). The owner's chosen image model, or the default one when they have
    not chosen. If that model is not there, the chat model's own provider if it can make images, otherwise the first image
    model any provider offers, so a job still gets its pictures. None when nothing can make them."""
    chosen = (wanted or "").strip()

    if not chosen and getattr(chat_provider, "own_images", False) and hasattr(chat_provider, "make_image"):
        return chat_provider, None  # a provider that keeps its agents' pictures to itself, when the owner has not chosen otherwise

    wanted = chosen or DEFAULT_MODEL

    if wanted:
        try:
            model = await registry.find_model(wanted)

            if model.kind == "image" and hasattr(registry.PROVIDERS[model.provider], "make_image"):
                return registry.PROVIDERS[model.provider](), model.id
        except ValueError:
            pass  # a model that has gone: fall back, so a job can still make its pictures

    if hasattr(chat_provider, "make_image"):
        return chat_provider, None

    for model in await registry.list_models("image"):
        if hasattr(registry.PROVIDERS[model.provider], "make_image"):
            return registry.PROVIDERS[model.provider](), model.id

    return None


class NoMaker:
    """Stands where an image model would be on an account that has none, so the job's other picture tools are still there."""

    async def make_image(self, prompt, references=(), model=None, shape=None):
        raise RuntimeError("No model on this account can make images. Add a key for a provider with an image model. Pictures already in the workspace can still be cut and checked.")


def as_type(png, kind):
    """The picture in the file type its name asks for. The models return PNG."""
    if kind == "PNG":
        return png

    from PIL import Image

    picture = Image.open(io.BytesIO(png))
    out = io.BytesIO()
    picture.convert("RGB").save(out, kind, quality=88) if kind == "JPEG" else picture.save(out, kind, quality=88)

    return out.getvalue()


def size_of(png):
    from PIL import Image

    return Image.open(io.BytesIO(png)).size


def cropped(source, target, kind, width, height):
    """Cuts a picture to exactly width by height: scaled to cover that shape, then trimmed evenly from the middle.
    Returns the size it started at, so the caller can say when it had to be enlarged."""
    from PIL import Image, ImageOps

    picture = Image.open(source)
    start = picture.size
    result = ImageOps.fit(picture.convert("RGB") if kind == "JPEG" else picture, (width, height), Image.LANCZOS)
    target.parent.mkdir(parents=True, exist_ok=True)
    result.save(target, kind, quality=88)

    return start


def for_looking(file):
    """A picture as the model is shown it: a PNG no bigger than it needs to be."""
    from PIL import Image

    picture = Image.open(file)
    picture.thumbnail((CHECK_PIXELS, CHECK_PIXELS))
    out = io.BytesIO()
    picture.convert("RGB").save(out, "PNG")

    return base64.b64encode(out.getvalue()).decode()


GIVEN = {}  # the pictures a user dropped onto an agent's image card, by agent, until the job is told of them
GIVEN_FOLDER = "assets/yours"
GIVEN_TYPES = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg"}
MOST_GIVEN = 12
MOST_GIVEN_BYTES = 15 * 1024 * 1024


def give(agent_id, workspace, files):
    """Saves pictures of the user's own, such as photographs and a logo, into the project for the job to use in place
    of made ones. files is a list of (name, bytes). Returns the paths they were saved under."""
    if not files or len(files) > MOST_GIVEN:
        raise ValueError(f"Give between 1 and {MOST_GIVEN} pictures at a time.")

    folder = Path(workspace) / GIVEN_FOLDER
    locks.check(workspace, folder)
    saved = []

    for name, data in files:
        stem = re.sub(r"[^A-Za-z0-9._-]+", "-", Path(name or "picture").stem).strip("-.") or "picture"
        kind = Path(name or "").suffix.lower()

        if kind not in GIVEN_TYPES:
            raise ValueError(f"{name} is not a picture. Give .png, .jpg, .webp, .gif or .svg files.")

        if not data or len(data) > MOST_GIVEN_BYTES:
            raise ValueError(f"{name} is empty or larger than {MOST_GIVEN_BYTES // (1024 * 1024)} MB.")

        folder.mkdir(parents=True, exist_ok=True)
        target, number = folder / f"{stem}{kind}", 1

        while target.exists():  # an earlier picture of the same name is kept
            number += 1
            target = folder / f"{stem}-{number}{kind}"

        target.write_bytes(data)
        saved.append(f"{GIVEN_FOLDER}/{target.name}")

    GIVEN.setdefault(agent_id, []).extend(saved)

    return saved


class ImageJob:
    """One job's pictures: who makes them, and how many it may still make."""

    def __init__(self, make, model_id=None, state=None, save=None, portrait=None):
        self.make = make  # async (prompt, references, model) -> png bytes
        self.model_id = model_id
        self.state = {"allowed": 0, "used": 0, **(state or {})}
        self.save = save
        self.portrait = portrait
        self.given = None  # returns the user's own pictures that have arrived since it was last asked

    @property
    def left(self):
        return max(0, self.state["allowed"] - self.state["used"])

    def keep(self):
        if self.save is not None:
            self.save(dict(self.state))

    def propose(self, count, purpose):
        """Runs only after the owner has approved it. The number is added to what the job may make."""
        count = int(count)

        if count < 1 or count > MAX_PROPOSED:
            return f"Error: propose between 1 and {MAX_PROPOSED} images."

        self.state["allowed"] += count
        self.keep()

        own = self.given() if self.given is not None else []
        yours = (
            f" The user also gave you {len(own)} picture{'s' if len(own) != 1 else ''} of their own to use: {', '.join(own)}. Look at them with check_images, "
            "use them wherever they fit in place of a made picture (a logo is used as it is, never redrawn), and name them as references for any picture you do make. "
            "They cost none of your number."
            if own else ""
        )

        return (
            f"Approved. You may now generate up to {self.left} image{'s' if self.left != 1 else ''} without asking again. "
            f"You do not have to use them all, and you cannot go past that number.{yours}"
        )

    def references(self, workspace, paths):
        found = []

        for path in paths or []:
            file = inside(workspace, path)

            if file.suffix.lower() not in REFERENCE_TYPES:
                raise ValueError(f"{path} is not a picture. A reference must be a .png, .jpg or .webp file.")

            if not file.is_file():
                raise FileNotFoundError(f"There is no file {path} to use as a reference.")

            found.append((file.read_bytes(), REFERENCE_TYPES[file.suffix.lower()]))

        return found

    async def generate(self, workspace, prompt, save_as="", references=None, use_my_headshot=False, shape=""):
        shape = (shape or "").strip().lower()

        if shape and shape not in SHAPES:
            return f"Error: shape must be one of {', '.join(SHAPES)}, or empty for the model's usual shape."

        if self.left < 1:
            asked = "have used every image you were allowed" if self.state["allowed"] else "have no images to generate yet"

            return (
                f"Error: you {asked} on this job ({self.state['used']} of {self.state['allowed']}). "
                f"To make more, call {PROPOSE_TOOL} with how many you need and what they are for, and the user decides."
            )

        references = list(references or [])

        if len(references) + bool(use_my_headshot and self.portrait) > MAX_REFERENCES:
            return f"Error: at most {MAX_REFERENCES} reference pictures can be used for one image."

        target, kind = None, "PNG"

        if (save_as or "").strip():
            if workspace is None:
                return "Error: this agent has no workspace to save a picture into. Leave save_as empty to show it in the chat."

            target = inside(workspace, save_as.strip())
            kind = SAVE_TYPES.get(target.suffix.lower())

            if lock := locks.covering(workspace, target):
                return f"Error: {locks.refusal(lock, save_as.strip())}"

            if kind is None:
                return "Error: save_as must end in .png, .jpg or .webp."

        pictures = self.references(workspace, references) if references else []

        if use_my_headshot and self.portrait:
            pictures.insert(0, (base64.b64decode(self.portrait), "image/png"))
            prompt = SELF_PORTRAIT + prompt

        self.state["used"] += 1  # taken before the picture is made, so several made at once cannot go past the number together

        try:
            png = await self.make(prompt, pictures, self.model_id, **({"shape": SHAPES[shape]} if shape else {}))
        except BaseException:
            self.state["used"] -= 1  # a picture that was never made does not count

            raise

        self.keep()
        where = "It is shown to the user."
        wide, high = await asyncio.to_thread(size_of, png)

        if target is not None:
            data = await asyncio.to_thread(as_type, png, kind)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            where = f"It is saved as {save_as.strip()} and shown to the user. For a phone version or any other size of it, use {CROP_TOOL}, not a shell command."

        return ToolResult(
            text=f"The image was generated, {wide} by {high} pixels. {where} You have {self.left} image{'s' if self.left != 1 else ''} left on this job.",
            image=base64.b64encode(png).decode(),
        )

    async def crop(self, workspace, path, save_as, width, height):
        """Cuts a picture in the workspace to an exact size, for a banner, a card or a phone layout. It makes no new image, so it costs none of the job's."""
        width, height = int(width), int(height)

        if not (1 <= width <= MAX_CROP_PIXELS and 1 <= height <= MAX_CROP_PIXELS):
            return f"Error: width and height must each be between 1 and {MAX_CROP_PIXELS} pixels."

        source, target = inside(workspace, path), inside(workspace, (save_as or "").strip())
        kind = SAVE_TYPES.get(target.suffix.lower())

        if source.suffix.lower() not in REFERENCE_TYPES or not source.is_file():
            return f"Error: {path} is not a picture in your workspace. Give a .png, .jpg or .webp file that exists."

        if kind is None:
            return "Error: save_as must end in .png, .jpg or .webp."

        if lock := locks.covering(workspace, target):
            return f"Error: {locks.refusal(lock, save_as.strip())}"

        was_wide, was_high = await asyncio.to_thread(cropped, source, target, kind, width, height)
        stretched = width > was_wide or height > was_high
        warning = f" The original is only {was_wide} by {was_high}, so this copy was enlarged and will look soft: use a smaller size or make the image again in a closer shape." if stretched else ""

        return f"Saved {save_as.strip()}, exactly {width} by {height} pixels, cut from the middle of {path} ({was_wide} by {was_high}).{warning}"

    async def check(self, workspace, paths):
        """Hands the agent pictures from its workspace to look at side by side. Looking costs none of the job's images."""
        paths = [path for path in paths or [] if (path or "").strip()]

        if not paths or len(paths) > MAX_CHECKED:
            return f"Error: give between 1 and {MAX_CHECKED} pictures to look at."

        files = []

        for path in paths:
            file = inside(workspace, path)

            if file.suffix.lower() not in REFERENCE_TYPES or not file.is_file():
                return f"Error: {path} is not a picture in your workspace. Give .png, .jpg or .webp files that exist."

            files.append(file)

        views = [await asyncio.to_thread(for_looking, file) for file in files]

        return ToolResult(
            text=(
                f"Attached in this order: {', '.join(paths)}. Compare them carefully. For a person: face shape, eyes, hair, skin tone, build and age. "
                "For a place: layout, materials, colours and light. Say plainly which pictures do not match, and make those again with the best one as a reference."
            ),
            views=views,
        )

    def tools(self, workspace=None):
        """The tools for an agent working in one workspace. Every agent on the job shares the same count."""
        workspace = Path(workspace) if workspace is not None else None
        price = pricing.tool_price("image")
        properties = {
            "prompt": {"type": "string", "description": "A detailed description of the image: subject, setting, light, style and framing."},
            "save_as": {
                "type": "string",
                "description": "Where to save it in your workspace, such as site/images/hero.jpg (.png, .jpg or .webp). Empty to only show it in the chat.",
            },
            "references": {
                "type": "array", "items": {"type": "string"},
                "description": f"Pictures already in your workspace to keep this one consistent with, up to {MAX_REFERENCES}. Empty for none.",
            },
        }

        properties["shape"] = {
            "type": "string", "enum": ["", *SHAPES],
            "description": "The shape of the picture: wide (16:9, for a banner or hero), landscape (3:2), square, portrait (2:3) or tall (9:16, for a phone). Empty for the model's usual shape.",
        }

        if self.portrait:
            properties["use_my_headshot"] = {"type": "boolean", "description": "True when the picture shows you, so your face matches your headshot. False otherwise."}

        async def generate(prompt, save_as="", references=None, use_my_headshot=False, shape=""):
            return await self.generate(workspace, prompt, save_as, references, use_my_headshot, shape)

        async def crop(path, save_as, width, height):
            return await self.crop(workspace, path, save_as, width, height)

        cutting = [] if workspace is None else [Tool(
            name=CROP_TOOL,
            description=(
                "Cut a picture in your workspace to an exact width and height in pixels, saved as a new file. Use it to make the sizes a design needs from one image, "
                "such as a wide desktop banner and a tall phone version, and smaller copies for small screens. It trims evenly from the middle and uses none of your images. "
                "The result tells you the true size of the original: use real sizes in width and height attributes."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "The picture to cut, in your workspace."},
                    "save_as": {"type": "string", "description": "Where to save the result (.png, .jpg or .webp). Give a new name to keep the original."},
                    "width": {"type": "integer", "description": "The width wanted, in pixels."},
                    "height": {"type": "integer", "description": "The height wanted, in pixels."},
                },
                "required": ["path", "save_as", "width", "height"],
                "additionalProperties": False,
            },
            function=crop,
            permission=GENERATE_TOOL,
            parallel=True,
        )]

        async def check(paths):
            return await self.check(workspace, paths)

        looking = [] if workspace is None else [Tool(
            name=CHECK_TOOL,
            description=(
                "Look at pictures in your workspace side by side, to check that the same person, product or place really looks the same across them, "
                f"or simply to see what a picture you made looks like. Up to {MAX_CHECKED} at once. Looking uses none of your images. "
                "Do this after making a set that must be consistent, before you use them."
            ),
            parameters={
                "type": "object",
                "properties": {"paths": {"type": "array", "items": {"type": "string"}, "description": "The pictures to look at, in the order you want them."}},
                "required": ["paths"],
                "additionalProperties": False,
            },
            function=check,
            permission=GENERATE_TOOL,
            parallel=True,
        )]

        return looking + cutting + [
            Tool(
                name=GENERATE_TOOL,
                description=(
                    "Generate an image from a description, show it to the user and, if you give save_as, save it into your workspace. "
                    "To keep the same person, product or place across several images, first make one clear reference image of it and save it, "
                    "then pass that file in references for every later image and say in the prompt what must stay the same. "
                    "Choose the shape to suit where the picture goes, and read the size it comes back at. "
                    f"Make other sizes of a picture, such as a phone version, with {CROP_TOOL}: it tells you when a picture is too small for the size you want. "
                    + (f"Afterwards use {CHECK_TOOL} to look at the set and make again any that do not match. " if looking else "")
                    + f"You have {self.left} image{'s' if self.left != 1 else ''} left on this job. For more, call {PROPOSE_TOOL} first."
                ),
                parameters={"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False},
                function=generate,
                timeout=IMAGE_SECONDS,
                parallel=True,  # each picture is its own file, so several can be made at the same time
            ),
            Tool(
                name=PROPOSE_TOOL,
                description=(
                    "Ask the user for a number of images you may generate on this job. Work out what the job needs first, then ask once for the lot: "
                    "say how many and what each is for. Once approved you generate freely up to that number, without asking again. "
                    f"You need not use them all and you cannot go past it. Each image costs about ${price:.2f}."
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "count": {"type": "integer", "description": "How many images you want to be allowed to generate."},
                        "purpose": {"type": "string", "description": "What they are for, as a short list the user can check: which images, for which pages or uses."},
                    },
                    "required": ["count", "purpose"],
                    "additionalProperties": False,
                },
                function=self.propose,
                needs_approval=True,  # always the user's decision, however much else the agent is trusted with
                permission=GENERATE_TOOL,
            ),
        ]
