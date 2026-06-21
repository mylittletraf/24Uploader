from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

VIDEO_EXTS = {".mp4", ".mkv", ".mov", ".avi", ".ts", ".wmv", ".m4v", ".flv"}

# Maps info.txt key → actor API field name (where different)
_FIELD_MAP = {
    "country": "country",
    "gender": "gender",
    "birth_date": "birth_date",
    "birth_place": "birth_place",
    "career_start_year": "career_start_year",
    "career_end_year": "career_end_year",
    "weight": "weight",
    "height": "height",
    "eye_color": "eye_color",
    "hair_color": "hair_color",
    "body_type": "body_type",
    "bra_size": "bra_size",
    "boobs_type": "boobs_type",
    "wikidata_id": "wikidata_id",
    "external_links": "external_links",
    "is_indexable": "is_indexable",
    "aliases": "aliases",
    "lang": "_lang",          # meta-field, not sent directly to API
}


@dataclass
class ActorScanResult:
    actor_name: str           # derived from folder name
    folder_path: Path
    video_files: list[Path] = field(default_factory=list)
    info_attrs: dict = field(default_factory=dict)
    info_lang: str = "ru"     # language of text fields in info.txt
    has_info_file: bool = False


def scan_actor_folder(folder: Path) -> ActorScanResult:
    """Scan a single actor folder: collect video files and parse info.txt."""
    result = ActorScanResult(
        actor_name=folder.name,
        folder_path=folder,
    )

    for entry in sorted(folder.iterdir()):
        if not entry.is_file():
            continue
        if entry.suffix.lower() in VIDEO_EXTS:
            result.video_files.append(entry)
        elif entry.name.lower() == "info.txt":
            result.has_info_file = True
            attrs, lang = _parse_info_file(entry)
            result.info_attrs = attrs
            result.info_lang = lang

    return result


def scan_folders(folders: list[Path]) -> list[ActorScanResult]:
    """Scan multiple actor folders, skip non-directories."""
    results = []
    for folder in folders:
        if folder.is_dir():
            results.append(scan_actor_folder(folder))
    return results


def _parse_info_file(path: Path) -> tuple[dict, str]:
    """Parse key=value info.txt. Returns (attrs_dict, language_code)."""
    attrs: dict = {}
    lang = "ru"

    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return attrs, lang

    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip().lower()
        value = value.strip()
        if not key or not value:
            continue

        if key not in _FIELD_MAP:
            continue

        mapped = _FIELD_MAP[key]

        if mapped == "_lang":
            lang = value.lower()
            continue

        if key == "aliases":
            attrs[mapped] = [a.strip() for a in value.split(",") if a.strip()]
        elif key == "external_links":
            attrs[mapped] = [u.strip() for u in value.split(",") if u.strip()]
        elif key == "is_indexable":
            attrs[mapped] = value.lower() in ("true", "1", "yes")
        elif key == "birth_date":
            attrs[mapped] = _parse_date(value)
        elif key in ("weight", "height", "career_start_year", "career_end_year"):
            try:
                attrs[mapped] = int(value)
            except ValueError:
                pass
        else:
            attrs[mapped] = value

    return attrs, lang


def _parse_date(value: str) -> str:
    """Convert DD.MM.YYYY or DD-MM-YYYY to ISO YYYY-MM-DD. Returns original on failure."""
    for sep in (".", "-"):
        parts = value.split(sep)
        if len(parts) == 3:
            try:
                d, m, y = int(parts[0]), int(parts[1]), int(parts[2])
                return f"{y:04d}-{m:02d}-{d:02d}"
            except ValueError:
                pass
    return value
