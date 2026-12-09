import base64
import binascii
import io

from PIL import Image, ImageOps

MAX_IMAGES = 4
MAX_IMAGE_BYTES = 5_000_000
MAX_IMAGE_CHARS = MAX_IMAGE_BYTES * 4 // 3 + 16
MAX_PIXELS = 40_000_000
MAX_EDGE = 1_600
ALLOWED_FORMATS = {"PNG", "JPEG", "WEBP", "GIF"}


def prepare_image(encoded):
    """Check an uploaded picture and return it as a base64 PNG that is at most MAX_EDGE pixels on a side."""
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("That image could not be read.")

    if len(raw) > MAX_IMAGE_BYTES:
        raise ValueError("Each image must be 5 MB or smaller.")

    try:
        with Image.open(io.BytesIO(raw)) as image:
            if image.format not in ALLOWED_FORMATS:
                raise ValueError("Images must be PNG, JPEG, WebP or GIF.")

            if image.width * image.height > MAX_PIXELS:
                raise ValueError("That image is too large.")

            image = ImageOps.exif_transpose(image)
            image = image.convert("RGBA" if "A" in image.getbands() or "transparency" in image.info else "RGB")
            image.thumbnail((MAX_EDGE, MAX_EDGE))

            out = io.BytesIO()
            image.save(out, "PNG")
    except ValueError:
        raise
    except (OSError, Image.DecompressionBombError):
        raise ValueError("That image could not be read.")

    return base64.b64encode(out.getvalue()).decode()