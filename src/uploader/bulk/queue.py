from __future__ import annotations

import json
import sqlite3
import threading
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any


# Video lifecycle: queued → encoding → encoded → uploading → ready | failed
VIDEO_STATUS_QUEUED = "queued"
VIDEO_STATUS_ENCODING = "encoding"
VIDEO_STATUS_ENCODED = "encoded"
VIDEO_STATUS_UPLOADING = "uploading"
VIDEO_STATUS_READY = "ready"
VIDEO_STATUS_FAILED = "failed"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS bulk_actors (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    folder_path TEXT    UNIQUE NOT NULL,
    name        TEXT    NOT NULL,
    info_attrs  TEXT    NOT NULL DEFAULT '{}',
    api_actor_id INTEGER,
    created_at  TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS bulk_videos (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    actor_id        INTEGER NOT NULL REFERENCES bulk_actors(id),
    file_path       TEXT    UNIQUE NOT NULL,
    external_id     TEXT,
    api_video_id    INTEGER,
    temp_dir        TEXT,
    status          TEXT    NOT NULL DEFAULT 'queued',
    error           TEXT,
    poster_path     TEXT,
    tag_ids         TEXT    NOT NULL DEFAULT '[]',
    category_ids    TEXT    NOT NULL DEFAULT '[]',
    actor_ids       TEXT    NOT NULL DEFAULT '[]',
    studio_ids      TEXT    NOT NULL DEFAULT '[]',
    translations_json TEXT  NOT NULL DEFAULT '{}',
    is_vertical     INTEGER,
    crop_filter     TEXT    NOT NULL DEFAULT '',
    rendition_heights TEXT  NOT NULL DEFAULT '[]',
    width           INTEGER,
    height          INTEGER,
    duration        REAL,
    created_at      TEXT    NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_bulk_videos_status   ON bulk_videos(status);
CREATE INDEX IF NOT EXISTS idx_bulk_videos_actor_id ON bulk_videos(actor_id);
"""


@dataclass
class BulkActor:
    id: int
    folder_path: str
    name: str
    info_attrs: dict = field(default_factory=dict)
    api_actor_id: int | None = None
    created_at: str = ""


@dataclass
class BulkVideo:
    id: int
    actor_id: int
    file_path: str
    external_id: str | None = None
    api_video_id: int | None = None
    temp_dir: str | None = None
    status: str = VIDEO_STATUS_QUEUED
    error: str | None = None
    poster_path: str | None = None
    tag_ids: list[int] = field(default_factory=list)
    category_ids: list[int] = field(default_factory=list)
    actor_ids: list[int] = field(default_factory=list)
    studio_ids: list[int] = field(default_factory=list)
    translations: dict = field(default_factory=dict)  # {lang: {title, slug, description, seo_*}}
    is_vertical: bool | None = None
    crop_filter: str = ""
    rendition_heights: list[int] = field(default_factory=list)  # empty = use config defaults
    width: int | None = None
    height: int | None = None
    duration: float | None = None
    created_at: str = ""

    # Joined from actor
    actor_name: str = ""
    actor_folder: str = ""


class BulkQueue:
    """Thread-safe SQLite-backed queue for bulk video processing."""

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self._lock = threading.Lock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db_path))
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def _init_db(self) -> None:
        with self._lock:
            with self._connect() as conn:
                conn.executescript(_SCHEMA)
                # Migrations for existing DBs
                for migration in (
                    "ALTER TABLE bulk_videos ADD COLUMN translations_json TEXT NOT NULL DEFAULT '{}'",
                    "ALTER TABLE bulk_videos ADD COLUMN studio_ids TEXT NOT NULL DEFAULT '[]'",
                    "ALTER TABLE bulk_videos ADD COLUMN is_vertical INTEGER",
                    "ALTER TABLE bulk_videos ADD COLUMN crop_filter TEXT NOT NULL DEFAULT ''",
                    "ALTER TABLE bulk_videos ADD COLUMN rendition_heights TEXT NOT NULL DEFAULT '[]'",
                    "ALTER TABLE bulk_videos ADD COLUMN width INTEGER",
                    "ALTER TABLE bulk_videos ADD COLUMN height INTEGER",
                    "ALTER TABLE bulk_videos ADD COLUMN duration REAL",
                ):
                    try:
                        conn.execute(migration)
                    except Exception:
                        pass  # column already exists

    # ------------------------------------------------------------------ actors

    def get_actor_by_id(self, actor_id: int) -> BulkActor | None:
        with self._lock:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT * FROM bulk_actors WHERE id = ?", (actor_id,)
                ).fetchone()
                return _row_to_actor(row) if row else None

    def get_actor_by_folder(self, folder_path: str) -> BulkActor | None:
        with self._lock:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT * FROM bulk_actors WHERE folder_path = ?", (folder_path,)
                ).fetchone()
                return _row_to_actor(row) if row else None

    def upsert_actor(
        self,
        folder_path: str,
        name: str,
        info_attrs: dict | None = None,
    ) -> BulkActor:
        now = datetime.now().isoformat()
        attrs_json = json.dumps(info_attrs or {})
        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO bulk_actors (folder_path, name, info_attrs, created_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(folder_path) DO UPDATE SET
                        name       = excluded.name,
                        info_attrs = excluded.info_attrs
                    """,
                    (folder_path, name, attrs_json, now),
                )
                row = conn.execute(
                    "SELECT * FROM bulk_actors WHERE folder_path = ?", (folder_path,)
                ).fetchone()
                return _row_to_actor(row)

    def update_actor_attrs(self, actor_id: int, info_attrs: dict) -> None:
        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    "UPDATE bulk_actors SET info_attrs = ? WHERE id = ?",
                    (json.dumps(info_attrs), actor_id),
                )

    def set_actor_api_id(self, actor_id: int, api_actor_id: int) -> None:
        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    "UPDATE bulk_actors SET api_actor_id = ? WHERE id = ?",
                    (api_actor_id, actor_id),
                )

    def list_actors(self) -> list[BulkActor]:
        with self._lock:
            with self._connect() as conn:
                rows = conn.execute(
                    "SELECT * FROM bulk_actors ORDER BY created_at DESC"
                ).fetchall()
                return [_row_to_actor(r) for r in rows]

    # ------------------------------------------------------------------ videos

    def add_video(self, actor_id: int, file_path: str) -> BulkVideo | None:
        """Insert video; returns None if file_path already exists (skip)."""
        now = datetime.now().isoformat()
        with self._lock:
            with self._connect() as conn:
                try:
                    conn.execute(
                        """
                        INSERT INTO bulk_videos (actor_id, file_path, created_at)
                        VALUES (?, ?, ?)
                        """,
                        (actor_id, file_path, now),
                    )
                except sqlite3.IntegrityError:
                    return None  # already exists
                row = conn.execute(
                    "SELECT bv.*, ba.name AS actor_name, ba.folder_path AS actor_folder"
                    " FROM bulk_videos bv JOIN bulk_actors ba ON ba.id = bv.actor_id"
                    " WHERE bv.file_path = ?",
                    (file_path,),
                ).fetchone()
                return _row_to_video(row)

    def update_video(self, video_id: int, **kwargs: Any) -> None:
        allowed = {
            "status", "error", "external_id", "api_video_id", "temp_dir",
            "poster_path", "tag_ids", "category_ids", "actor_ids", "studio_ids",
            "translations", "is_vertical", "crop_filter", "rendition_heights",
            "width", "height", "duration",
        }
        updates: dict[str, Any] = {}
        for k, v in kwargs.items():
            if k not in allowed:
                raise ValueError(f"Unknown field: {k}")
            if k in ("tag_ids", "category_ids", "actor_ids", "studio_ids", "rendition_heights"):
                v = json.dumps(v)
            elif k == "translations":
                v = json.dumps(v)
                k = "translations_json"
            updates[k] = v
        if not updates:
            return
        cols = ", ".join(f"{k} = ?" for k in updates)
        vals = list(updates.values()) + [video_id]
        with self._lock:
            with self._connect() as conn:
                conn.execute(f"UPDATE bulk_videos SET {cols} WHERE id = ?", vals)

    def get_video(self, video_id: int) -> BulkVideo | None:
        with self._lock:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT bv.*, ba.name AS actor_name, ba.folder_path AS actor_folder"
                    " FROM bulk_videos bv JOIN bulk_actors ba ON ba.id = bv.actor_id"
                    " WHERE bv.id = ?",
                    (video_id,),
                ).fetchone()
                return _row_to_video(row) if row else None

    def list_videos(self, actor_id: int | None = None, status: str | None = None) -> list[BulkVideo]:
        where_parts: list[str] = []
        params: list[Any] = []
        if actor_id is not None:
            where_parts.append("bv.actor_id = ?")
            params.append(actor_id)
        if status is not None:
            where_parts.append("bv.status = ?")
            params.append(status)
        where = ("WHERE " + " AND ".join(where_parts)) if where_parts else ""
        with self._lock:
            with self._connect() as conn:
                rows = conn.execute(
                    f"SELECT bv.*, ba.name AS actor_name, ba.folder_path AS actor_folder"
                    f" FROM bulk_videos bv JOIN bulk_actors ba ON ba.id = bv.actor_id"
                    f" {where} ORDER BY ba.name, bv.file_path",
                    params,
                ).fetchall()
                return [_row_to_video(r) for r in rows]

    def next_queued_video(self, exclude_actor_ids: list[int] | None = None) -> BulkVideo | None:
        with self._lock:
            with self._connect() as conn:
                if exclude_actor_ids:
                    placeholders = ",".join("?" * len(exclude_actor_ids))
                    row = conn.execute(
                        f"SELECT bv.*, ba.name AS actor_name, ba.folder_path AS actor_folder"
                        f" FROM bulk_videos bv JOIN bulk_actors ba ON ba.id = bv.actor_id"
                        f" WHERE bv.status = 'queued' AND bv.actor_id NOT IN ({placeholders})"
                        f" ORDER BY bv.id LIMIT 1",
                        exclude_actor_ids,
                    ).fetchone()
                else:
                    row = conn.execute(
                        "SELECT bv.*, ba.name AS actor_name, ba.folder_path AS actor_folder"
                        " FROM bulk_videos bv JOIN bulk_actors ba ON ba.id = bv.actor_id"
                        " WHERE bv.status = 'queued'"
                        " ORDER BY bv.id LIMIT 1"
                    ).fetchone()
                return _row_to_video(row) if row else None

    def count_by_status(self) -> dict[str, int]:
        with self._lock:
            with self._connect() as conn:
                rows = conn.execute(
                    "SELECT status, COUNT(*) AS cnt FROM bulk_videos GROUP BY status"
                ).fetchall()
                return {r["status"]: r["cnt"] for r in rows}

    def rename_actor(self, actor_id: int, new_name: str) -> None:
        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    "UPDATE bulk_actors SET name = ? WHERE id = ?",
                    (new_name, actor_id),
                )

    def delete_video(self, video_id: int) -> None:
        """Delete a video; also delete its actor if no videos remain."""
        with self._lock:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT actor_id FROM bulk_videos WHERE id = ?", (video_id,)
                ).fetchone()
                if not row:
                    return
                actor_id = row["actor_id"]
                conn.execute("DELETE FROM bulk_videos WHERE id = ?", (video_id,))
                remaining = conn.execute(
                    "SELECT COUNT(*) FROM bulk_videos WHERE actor_id = ?", (actor_id,)
                ).fetchone()[0]
                if remaining == 0:
                    conn.execute("DELETE FROM bulk_actors WHERE id = ?", (actor_id,))

    def delete_actor_and_videos(self, actor_id: int) -> None:
        with self._lock:
            with self._connect() as conn:
                conn.execute("DELETE FROM bulk_videos WHERE actor_id = ?", (actor_id,))
                conn.execute("DELETE FROM bulk_actors WHERE id = ?", (actor_id,))


# ------------------------------------------------------------------ helpers

def _row_to_actor(row: sqlite3.Row) -> BulkActor:
    return BulkActor(
        id=row["id"],
        folder_path=row["folder_path"],
        name=row["name"],
        info_attrs=json.loads(row["info_attrs"] or "{}"),
        api_actor_id=row["api_actor_id"],
        created_at=row["created_at"],
    )


def _row_to_video(row: sqlite3.Row) -> BulkVideo:
    keys = row.keys()
    tr_raw = row["translations_json"] if "translations_json" in keys else "{}"
    translations = json.loads(tr_raw or "{}")
    # Migrate old-style columns if new JSON is empty
    if not translations:
        ru_title = row["title_ru"] if "title_ru" in keys else None
        en_title = row["title_en"] if "title_en" in keys else None
        ru_desc  = row["description_ru"] if "description_ru" in keys else None
        if ru_title or ru_desc:
            translations["ru"] = {"title": ru_title or "", "description": ru_desc or ""}
        if en_title:
            translations["en"] = {"title": en_title, "description": ""}
    raw_iv = row["is_vertical"] if "is_vertical" in keys else None
    is_vertical: bool | None = None if raw_iv is None else bool(raw_iv)
    crop_filter = (row["crop_filter"] if "crop_filter" in keys else "") or ""
    rendition_heights: list[int] = json.loads(
        (row["rendition_heights"] if "rendition_heights" in keys else None) or "[]"
    )
    width  = row["width"]  if "width"  in keys else None
    height = row["height"] if "height" in keys else None
    duration = row["duration"] if "duration" in keys else None
    return BulkVideo(
        id=row["id"],
        actor_id=row["actor_id"],
        file_path=row["file_path"],
        external_id=row["external_id"],
        api_video_id=row["api_video_id"],
        temp_dir=row["temp_dir"],
        status=row["status"],
        error=row["error"],
        poster_path=row["poster_path"],
        tag_ids=json.loads(row["tag_ids"] or "[]"),
        category_ids=json.loads(row["category_ids"] or "[]"),
        actor_ids=json.loads(row["actor_ids"] or "[]"),
        studio_ids=json.loads(row["studio_ids"] or "[]") if "studio_ids" in keys else [],
        translations=translations,
        is_vertical=is_vertical,
        crop_filter=crop_filter,
        rendition_heights=rendition_heights,
        width=width,
        height=height,
        duration=duration,
        created_at=row["created_at"],
        actor_name=row["actor_name"] if "actor_name" in keys else "",
        actor_folder=row["actor_folder"] if "actor_folder" in keys else "",
    )
