from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path

from uploader.config import _config_dir
from uploader.session import UploadSession

log = logging.getLogger(__name__)

_DRAFT_DIR_NAME = "drafts"


def _drafts_dir() -> Path:
    d = _config_dir() / _DRAFT_DIR_NAME
    d.mkdir(parents=True, exist_ok=True)
    return d


def _draft_path(external_id: str) -> Path:
    return _drafts_dir() / f"{external_id}.json"


def save_draft(session: UploadSession) -> None:
    """Persist serialisable session fields. Silent on error."""
    if not session.external_id:
        return
    data = {
        "external_id": session.external_id,
        "source_path": session.source_path,
        "selected_renditions": sorted(session.selected_renditions),
        "translations": session.translations,
        "tag_ids": session.tag_ids,
        "category_ids": session.category_ids,
        "actor_ids": session.actor_ids,
        "video_storage_id": session.video_storage_id,
        "image_storage_id": session.image_storage_id,
        "saved_at": datetime.now(timezone.utc).isoformat(),
    }
    try:
        _draft_path(session.external_id).write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except OSError as e:
        log.warning("Cannot save draft: %s", e)


def load_draft(external_id: str) -> dict | None:
    """Return draft dict if one exists for this external_id, else None."""
    path = _draft_path(external_id)
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:
        log.warning("Cannot read draft %s: %s", path, e)
        return None


def delete_draft(external_id: str) -> None:
    try:
        _draft_path(external_id).unlink(missing_ok=True)
    except OSError:
        pass


def apply_draft(draft: dict, session: UploadSession) -> None:
    """Write draft values back into session."""
    session.selected_renditions = set(draft.get("selected_renditions", [720, 480]))
    session.selected_renditions |= {720, 480}   # always keep mandatory
    session.translations = draft.get("translations", [])
    session.tag_ids = draft.get("tag_ids", [])
    session.category_ids = draft.get("category_ids", [])
    session.actor_ids = draft.get("actor_ids", [])
    session.video_storage_id = draft.get("video_storage_id")
    session.image_storage_id = draft.get("image_storage_id")
