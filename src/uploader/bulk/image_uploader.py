from __future__ import annotations

import logging
from pathlib import Path

from PIL import Image

from uploader.api.models import StorageServer
from uploader.config import AppConfig
from uploader.upload.factory import get_uploader

log = logging.getLogger(__name__)

# Target dimensions per entity type (width, height). None = preserve original.
CROP_SPECS: dict[str, tuple[int, int] | None] = {
    "video_poster":    (1920, 1080),  # 16:9, no downscale from source — handled specially
    "actor_photo":     (800, 600),    # 4:3
    "actor_cover":     (3840, 661),   # ~2261:389 per spec
    "category_poster": (300, 300),    # 1:1
    "tag_icon":        (64, 64),      # 1:1 (circular display, square source)
    # OG images — 1200×630 (1.91:1) for all entity types
    "actor_og":        (1200, 630),
    "tag_og":          (1200, 630),
    "category_og":     (1200, 630),
    "studio_og":       (1200, 630),
}

# When the primary image is uploaded, automatically also create an OG image from the same source.
# Maps primary role → og role.
OG_AUTO_ROLES: dict[str, str] = {
    "actor_photo":     "actor_og",
    "tag_icon":        "tag_og",
    "category_poster": "category_og",
    "studio_preview":  "studio_og",
}

# Poster variants: (filename, ratio_w, ratio_h, sort_order)
# sort_order=0 is the primary poster used by the frontend.
_POSTER_VARIANTS = [
    ("poster.webp",     16, 9, 0),
    ("poster_4x3.webp",  4, 3, 1),
    ("poster_1x1.webp",  1, 1, 2),
]


def _open_source(source: Path) -> Image.Image:
    """Open an image, preserving transparency.

    Returns an RGBA image when the source has an alpha channel (or palette
    transparency), otherwise RGB. This keeps PNG transparency intact through
    the WebP conversion instead of flattening it to black.
    """
    img = Image.open(source)
    has_alpha = img.mode in ("RGBA", "LA", "PA") or (
        img.mode == "P" and "transparency" in img.info
    )
    return img.convert("RGBA") if has_alpha else img.convert("RGB")


def resize_and_crop(img: Image.Image, target_w: int, target_h: int) -> Image.Image:
    """Scale image to fill (target_w × target_h), then center-crop to exact size."""
    src_w, src_h = img.size
    scale = max(target_w / src_w, target_h / src_h)
    new_w = int(src_w * scale)
    new_h = int(src_h * scale)
    img = img.resize((new_w, new_h), Image.LANCZOS)

    left = (new_w - target_w) // 2
    top = (new_h - target_h) // 2
    return img.crop((left, top, left + target_w, top + target_h))


def fit_into(img: Image.Image, target_w: int, target_h: int) -> Image.Image:
    """Scale image to fit entirely within (target_w × target_h) without cropping,
    then center it on a transparent target-sized canvas (letterbox/pillarbox).

    Unlike resize_and_crop, nothing is cut off: wide images are fit by width and
    padded top/bottom, tall images are fit by height and padded left/right. The
    padding is fully transparent, so the result is always RGBA.
    """
    src_w, src_h = img.size
    scale = min(target_w / src_w, target_h / src_h)
    new_w = max(1, round(src_w * scale))
    new_h = max(1, round(src_h * scale))
    resized = img.resize((new_w, new_h), Image.LANCZOS)
    if resized.mode != "RGBA":
        resized = resized.convert("RGBA")

    canvas = Image.new("RGBA", (target_w, target_h), (0, 0, 0, 0))
    offset = ((target_w - new_w) // 2, (target_h - new_h) // 2)
    canvas.paste(resized, offset, resized)  # use the image's own alpha as mask
    return canvas


def _crop_to_ratio(img: Image.Image, ratio_w: int, ratio_h: int) -> Image.Image:
    """Pure center-crop to ratio_w:ratio_h without any scaling."""
    src_w, src_h = img.size
    target_w = src_w
    target_h = (src_w * ratio_h) // ratio_w
    if target_h > src_h:
        target_h = src_h
        target_w = (src_h * ratio_w) // ratio_h
    left = (src_w - target_w) // 2
    top = (src_h - target_h) // 2
    return img.crop((left, top, left + target_w, top + target_h))


def prepare_og_image(source: Path, output_path: Path) -> Path:
    """Fit source into 1200×630 (1.91:1 OG format) without cropping, save as WebP quality=85."""
    img = _open_source(source)
    img = fit_into(img, 1200, 630)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(str(output_path), "WEBP", quality=85)
    return output_path


def prepare_poster_variants(
    source: Path, output_dir: Path
) -> list[tuple[Path, str, int, int, int]]:
    """
    From source frame create 3 center-cropped poster variants (16:9, 4:3, 1:1).
    Returns list of (output_path, filename, width, height, sort_order).
    The 16:9 variant overwrites source's name (poster.webp) with the cropped version.
    """
    img = _open_source(source)
    output_dir.mkdir(parents=True, exist_ok=True)
    results = []
    for filename, ratio_w, ratio_h, sort_order in _POSTER_VARIANTS:
        cropped = _crop_to_ratio(img, ratio_w, ratio_h)
        out = output_dir / filename
        cropped.save(str(out), "WEBP", quality=100)
        w, h = cropped.size
        results.append((out, filename, w, h, sort_order))
    return results


def prepare_image(
    source: Path,
    entity_type: str,
    output_path: Path,
) -> Path:
    """
    Resize/crop source image for the given entity type, save as WebP to output_path.
    For 'video_poster': keeps original resolution (no upscale), just ensures 16:9 crop.
    Returns output_path.
    """
    spec = CROP_SPECS.get(entity_type)
    img = _open_source(source)

    if entity_type == "video_poster":
        # 16:9 crop from original without downscaling
        src_w, src_h = img.size
        target_h = src_h
        target_w = (src_h * 16) // 9
        if target_w > src_w:
            # Source is taller than 16:9 — crop height instead
            target_w = src_w
            target_h = (src_w * 9) // 16
        img = resize_and_crop(img, target_w, target_h)
    elif entity_type.endswith("_og") and spec is not None:
        # OG images: fit the whole image without cropping the sides.
        img = fit_into(img, spec[0], spec[1])
    elif spec is not None:
        img = resize_and_crop(img, spec[0], spec[1])

    output_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(str(output_path), "WEBP", quality=100)
    return output_path


def upload_image_to_storage(
    image_path: Path,
    storage_server: StorageServer,
    remote_subpath: str,
    config: AppConfig,
) -> str:
    """
    Upload image_path to storage_server at remote_subpath (relative to upload_path base).
    Applies default_image_server_upload_path override when upload_path is empty/relative.
    Returns remote_subpath on success.
    """
    # Apply upload_path override when backend has empty/relative upload_path
    raw_path = storage_server.upload_path or ""
    is_abs = raw_path.startswith("/") or (len(raw_path) > 1 and raw_path[1] == ":")
    if not is_abs and config.default_image_server_upload_path:
        base_override = config.default_image_server_upload_path.rstrip("/")
        new_path = f"{base_override}/{raw_path}" if raw_path else base_override
        storage_server = storage_server.model_copy(update={"upload_path": new_path})

    creds = config.get_server_creds(storage_server.id)
    uploader = get_uploader(storage_server, creds, mirror_root=config.mirror_dir)
    is_local = storage_server.backend.lower() == "local"

    if is_local:
        # LocalUploader._base is already set to upload_path — just pass rel path
        remote = remote_subpath
    else:
        base = storage_server.upload_path.rstrip("/")
        remote = f"{base}/{remote_subpath}"

    log.debug("Uploading image %s → %s (local=%s)", image_path.name, remote, is_local)
    uploader.connect()
    try:
        parent = remote.rsplit("/", 1)[0] if "/" in remote else ""
        if parent:
            uploader.makedirs(parent)
        uploader.upload_file(image_path, remote)
    finally:
        uploader.disconnect()

    return remote_subpath
