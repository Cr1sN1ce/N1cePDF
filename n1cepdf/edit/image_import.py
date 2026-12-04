"""Bounded image decoding shared by PDF placement and document editing."""
from __future__ import annotations

import io
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError

MAX_IMAGE_BYTES = 50 * 1024 * 1024
MAX_IMAGE_PIXELS = 100_000_000
IMAGE_EXTENSIONS = frozenset((".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff", ".gif"))
IMAGE_FILTER = "Images (*.png *.jpg *.jpeg *.webp *.bmp *.tif *.tiff *.gif)"
_FORMATS = ("PNG", "JPEG", "WEBP", "BMP", "TIFF", "GIF")


class ImageImportError(ValueError):
    pass


def read_image(path: str | Path) -> tuple[bytes, int, int]:
    with Path(path).open("rb") as stream:
        return decode_image(stream.read(MAX_IMAGE_BYTES + 1))


def decode_image(data: bytes) -> tuple[bytes, int, int]:
    if len(data) > MAX_IMAGE_BYTES:
        raise ImageImportError("Images larger than 50 MiB are not supported.")
    try:
        with Image.open(io.BytesIO(data), formats=_FORMATS) as source:
            if source.width * source.height > MAX_IMAGE_PIXELS:
                raise ImageImportError("Images larger than 100 million pixels are not supported.")
            if getattr(source, "is_animated", False):
                raise ImageImportError("Choose a single-frame image.")
            source.load()
            orientation = source.getexif().get(274, 1)
            if source.format in ("PNG", "JPEG", "WEBP") and orientation == 1:
                return data, source.width, source.height
            with ImageOps.exif_transpose(source) as image:
                output = io.BytesIO()
                alpha = "A" in image.getbands() or "transparency" in image.info
                image.convert("RGBA" if alpha else "RGB").save(output, "PNG")
                if output.tell() > MAX_IMAGE_BYTES:
                    raise ImageImportError("The converted image exceeds 50 MiB.")
                return output.getvalue(), image.width, image.height
    except Image.DecompressionBombError as error:
        raise ImageImportError("The image dimensions exceed the decoding limit.") from error
    except (OSError, UnidentifiedImageError) as error:
        raise ImageImportError("Could not decode the image. Choose PNG, JPEG, WebP, BMP, TIFF or static GIF.") from error
