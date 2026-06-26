from __future__ import annotations

from uploader.config import WatermarkConfig

_CORNER_EXPR: dict[str, tuple[str, str]] = {
    "top-left":     ("ox", "oy"),
    "top-right":    ("W-w-ox", "oy"),
    "bottom-left":  ("ox", "H-h-oy"),
    "bottom-right": ("W-w-ox", "H-h-oy"),
}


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

    base_scale = f"scale={height}:-2" if is_vertical else f"scale=-2:{height}"
    base_filter = f"{crop},{base_scale}" if crop else base_scale
    return (
        f"[0:v]{base_filter}[base];"
        f"[1:v]{wm_chain}[wm];"
        f"[base][wm]overlay={x_expr}:{y_expr}"
    )


def vf_scale(height: int, is_vertical: bool = False, crop: str = "") -> str:
    scale = f"scale={height}:-2" if is_vertical else f"scale=-2:{height}"
    return f"{crop},{scale}" if crop else scale
