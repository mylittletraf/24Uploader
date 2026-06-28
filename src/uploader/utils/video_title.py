"""Fallback video title derived from the source file name."""
from __future__ import annotations

import re
from pathlib import Path

from uploader.utils.slugify import slugify


def title_from_filename(file_path: str) -> str:
    """Human-ish title from a file name: stem with underscores/dots → spaces."""
    stem = Path(file_path).stem
    cleaned = re.sub(r"[._]+", " ", stem)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned or stem or "video"


def ensure_title(translations: list[dict], file_path: str) -> list[dict]:
    """Guarantee at least one translation carries a title.

    If no translation has a (non-blank) title, derive a Russian title from the
    file name — updating the existing ``ru`` entry or appending one. The list is
    mutated in place and returned.
    """
    if any((t.get("title") or "").strip() for t in translations):
        return translations
    fallback = title_from_filename(file_path)
    ru = next((t for t in translations if t.get("language") == "ru"), None)
    if ru is not None:
        ru["title"] = fallback
        if not (ru.get("slug") or "").strip():
            ru["slug"] = slugify(fallback)
    else:
        translations.append({
            "language": "ru",
            "title": fallback,
            "slug": slugify(fallback),
            "description": "",
        })
    return translations
