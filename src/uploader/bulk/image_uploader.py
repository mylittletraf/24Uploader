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
    "video_poster":    (1920, 1080),  # 16:9 (9:16 for vertical) — handled specially
    "actor_photo":     (1200, 1600),  # 3:4 portrait, no upscale below MIN_SPECS floor
    "actor_cover":     (1920, 1080),  # 16:9
    "category_poster": (600, 600),    # 1:1 object-cover
    "tag_icon":        (600, 600),    # 1:1 object-cover (round avatar in header)
    # Collections (SeoCollection): one cover_image serves both the /collections
    # card (1280×720) and the detail banner (1920×1080) — upload the larger so it
    # works for both. cover_poster is derived from cover_video, not uploaded here.
    "collection_cover": (1920, 1080),  # 16:9
    # OG images — 1200×630 (1.91:1) for all entity types
    "actor_og":        (1200, 630),
    "tag_og":          (1200, 630),
    "category_og":     (1200, 630),
    "studio_og":       (1200, 630),
    "collection_og":   (1200, 630),
}

# Roles where a small source must not be upscaled to the full CROP_SPECS target:
# the image keeps its native resolution down to this floor (same aspect ratio).
MIN_SPECS: dict[str, tuple[int, int]] = {
    "actor_photo":      (600, 800),  # 3:4
    "category_poster":  (400, 400),  # 1:1
    "tag_icon":         (400, 400),  # 1:1
    "collection_cover": (640, 360),  # 16:9
}

# When the primary image is uploaded, automatically also create an OG image from the same source.
# Maps primary role → og role.
OG_AUTO_ROLES: dict[str, str] = {
    "actor_photo":     "actor_og",
    "tag_icon":        "tag_og",
    "category_poster": "category_og",
    "studio_preview":  "studio_og",
    "collection_cover": "collection_og",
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


def _fit_square_bounded(img: Image.Image, max_side: int, min_side: int) -> Image.Image:
    """Contain *img* in a transparent square whose side = clamp(longest, min, max).

    For logos: the image is never cropped, its longest side is scaled to the
    square side (downscaled if larger than *max_side*, upscaled only up to
    *min_side*), and the shorter side is padded with transparency.
    """
    w, h = img.size
    side = max(min_side, min(max_side, max(w, h)))
    return fit_into(img, side, side)


def resize_bounded(
    img: Image.Image, max_w: int, max_h: int, min_w: int, min_h: int
) -> Image.Image:
    """Center-crop to the target ratio, then scale into the [min, max] box.

    The aspect ratio of (max_w, max_h) must equal that of (min_w, min_h). Large
    sources are downscaled to (max_w, max_h); sources already inside the box keep
    their native resolution (no upscaling); sources below the floor are upscaled
    only up to (min_w, min_h). Ratio is preserved throughout.
    """
    cropped = _crop_to_ratio(img, max_w, max_h)
    cw, _ch = cropped.size
    if cw >= max_w:
        return cropped.resize((max_w, max_h), Image.LANCZOS)
    if cw <= min_w:
        return cropped.resize((min_w, min_h), Image.LANCZOS)
    return cropped  # native resolution, already within bounds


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
    crop_box: tuple[int, int, int, int] | None = None,
) -> Path:
    """
    Resize/crop source image for the given entity type, save as WebP to output_path.
    Behavior per role: 'video_poster' → 16:9 (or 9:16 for vertical sources),
    capped/floored; 'studio_preview' → logo contained in a transparent square;
    '*_og' → fit into 1.91:1 without cropping; roles in MIN_SPECS → object-cover
    capped at the target and never upscaled below the floor; others → object-cover.
    If `crop_box` (left, top, right, bottom in source pixels) is given — e.g. from
    an interactive crop dialog — the source is cropped to it first; the box is
    expected to already match the target aspect ratio, so the subsequent resize
    does not cut anything further.
    Returns output_path.
    """
    spec = CROP_SPECS.get(entity_type)
    img = _open_source(source)
    if crop_box is not None:
        img = img.crop(crop_box)

    if entity_type == "video_poster":
        # Orientation-aware: 16:9 for horizontal, 9:16 for vertical (shorts).
        # Capped at the recommended size, floored at the minimum, native in between.
        w, h = img.size
        if h > w:
            img = resize_bounded(img, 1080, 1920, 720, 1280)   # shorts poster
        else:
            img = resize_bounded(img, 1920, 1080, 640, 360)     # video poster
    elif entity_type == "studio_preview":
        # Studio logo: contained (not cropped) in a transparent square, longest
        # side 256..512 px. Needs a transparent PNG/WebP source to look right.
        img = _fit_square_bounded(img, max_side=512, min_side=256)
    elif entity_type.endswith("_og") and spec is not None:
        # OG images: fit the whole image without cropping the sides.
        img = fit_into(img, spec[0], spec[1])
    elif entity_type in MIN_SPECS and spec is not None:
        # Roles with a minimum resolution: cap at the target, never upscale below
        # the floor (e.g. actor photo 1200×1600, min 600×800).
        mn = MIN_SPECS[entity_type]
        img = resize_bounded(img, spec[0], spec[1], mn[0], mn[1])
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
