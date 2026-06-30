from __future__ import annotations

from uploader.config import WatermarkConfig

_CORNER_EXPR: dict[str, tuple[str, str]] = {
    "top-left":     ("ox", "oy"),
    "top-right":    ("W-w-ox", "oy"),
    "bottom-left":  ("ox", "H-h-oy"),
    "bottom-right": ("W-w-ox", "H-h-oy"),
}

# Bake a non-square sample aspect ratio into pixel dimensions so anamorphic
# sources (e.g. a vertical clip stored in a 1920x1080 coded frame) become true
# square-pixel video before the target scale. For square pixels dar == iw/ih,
# so this resolves to scale=iw:ih + setsar=1 — a no-op.
SAR_NORMALIZE = "scale=trunc(ih*dar/2)*2:ih,setsar=1"


def _base_scale(height: int, is_vertical: bool, crop: str) -> str:
    """crop (coded space) -> SAR normalize -> scale to target short side."""
    scale = f"scale={height}:-2" if is_vertical else f"scale=-2:{height}"
    parts = [p for p in (crop, SAR_NORMALIZE, scale) if p]
    return ",".join(parts)


def build_filter_complex(
    height: int,
    wm: WatermarkConfig,
    is_vertical: bool = False,
    crop: str = "",
) -> str | None:
    """Return filter_complex string for watermark overlay, or None if disabled."""
    if not wm.enabled or not wm.path:
        return None

    corner = wm.corner if wm.corner in _CORNER_EXPR else "bottom-right"
    x_expr, y_expr = _CORNER_EXPR[corner]
    ox, oy = wm.offset_x, wm.offset_y
    x_expr = x_expr.replace("ox", str(ox)).replace("oy", str(oy))
    y_expr = y_expr.replace("ox", str(ox)).replace("oy", str(oy))

    scale_part = ""
    if wm.scale_pct and wm.scale_pct > 0:
        scale_part = f"scale=iw*{wm.scale_pct}/100:-1,"
    opacity_part = f"colorchannelmixer=aa={wm.opacity:.3f}" if wm.opacity < 1.0 else ""

    wm_chain = f"format=rgba,{scale_part}{opacity_part}" if (scale_part or opacity_part) else "format=rgba"
    wm_chain = wm_chain.rstrip(",")

    base_filter = _base_scale(height, is_vertical, crop)
    return (
        f"[0:v]{base_filter}[base];"
        f"[1:v]{wm_chain}[wm];"
        f"[base][wm]overlay={x_expr}:{y_expr}"
    )


def vf_scale(height: int, is_vertical: bool = False, crop: str = "") -> str:
    return _base_scale(height, is_vertical, crop)
