from __future__ import annotations

import logging
import threading
from typing import Any

import httpx

from uploader.api.models import (
    ActorItem,
    ActorListResponse,
    CollectionItem,
    CollectionListResponse,
    CompleteUploadRequest,
    CompleteUploadResponse,
    StorageServer,
    TagItem,
    TagListResponse,
    VerifyFilesResponse,
    VideoCreateRequest,
    VideoCreateResponse,
    VideoDetail,
    VideoListResponse,
)

log = logging.getLogger(__name__)


class AuthError(Exception):
    pass


class PermissionError(Exception):
    pass


class ConflictError(Exception):
    def __init__(self, message: str, existing_id: int | None = None) -> None:
        super().__init__(message)
        self.existing_id = existing_id


class ApiError(Exception):
    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(f"HTTP {status_code}: {message}")
        self.status_code = status_code


class ApiClient:
    def __init__(self, base_url: str, timeout: float = 60.0) -> None:
        self._base_url = base_url.rstrip("/")
        self._access_token: str = ""
        self._refresh_token: str = ""
        self._refresh_lock = threading.Lock()
        self._timeout = timeout
        # Each OS thread gets its own httpx.Client — httpx.Client is NOT thread-safe.
        self._local = threading.local()

    @property
    def _client(self) -> httpx.Client:
        if not hasattr(self._local, "client"):
            self._local.client = httpx.Client(timeout=self._timeout)
        return self._local.client

    def close(self) -> None:
        # Close the client of the calling thread only; other threads clean up on GC.
        if hasattr(self._local, "client"):
            self._local.client.close()

    # ------------------------------------------------------------------ auth

    def login(self, username: str, password: str) -> None:
        resp = self._client.post(
            f"{self._base_url}/auth/login/",
            json={"username": username, "password": password},
        )
        if resp.status_code == 401:
            raise AuthError("Invalid credentials")
        _raise_for_status(resp)
        data = resp.json()
        self._access_token = data["access"]
        self._refresh_token = data["refresh"]
        log.debug("Logged in as %s", username)

    def _refresh(self, old_access: str) -> None:
        with self._refresh_lock:
            # Another thread may have already refreshed
            if self._access_token != old_access:
                return
            resp = self._client.post(
                f"{self._base_url}/auth/refresh/",
                json={"refresh": self._refresh_token},
            )
            if resp.status_code in (401, 400):
                raise AuthError("Session expired — please log in again")
            _raise_for_status(resp)
            data = resp.json()
            self._access_token = data["access"]
            self._refresh_token = data.get("refresh", self._refresh_token)

    def _request(self, method: str, path: str, **kwargs) -> httpx.Response:
        import time as _time
        headers = kwargs.pop("headers", {})
        headers["Authorization"] = f"Bearer {self._access_token}"
        url = f"{self._base_url}{path}"

        for attempt in range(4):
            resp = self._client.request(method, url, headers=headers, **kwargs)

            if resp.status_code == 429:
                retry_after = resp.headers.get("Retry-After")
                delay = float(retry_after) if retry_after else (2 ** attempt * 5)
                log.warning("429 rate-limit on %s %s — waiting %.0fs (attempt %d)", method, path, delay, attempt + 1)
                _time.sleep(delay)
                continue

            if resp.status_code == 401:
                old = self._access_token
                self._refresh(old)
                headers["Authorization"] = f"Bearer {self._access_token}"
                resp = self._client.request(method, url, headers=headers, **kwargs)

            if resp.status_code == 403:
                raise PermissionError("Access denied — account has no staff permissions")
            if resp.status_code == 409:
                try:
                    data = resp.json()
                    existing_id = data.get("id")
                except Exception:
                    existing_id = None
                raise ConflictError(resp.text, existing_id=existing_id)
            _raise_for_status(resp)
            return resp

        raise ApiError(429, f"Rate-limited after 4 attempts on {method} {path}")

    # ------------------------------------------------------------------ storage servers

    def get_storage_servers(self, server_type: str = "video") -> list[StorageServer]:
        resp = self._request("GET", f"/admin/storage-servers/?type={server_type}")
        data = resp.json()
        results = data if isinstance(data, list) else data.get("results", data)
        return [StorageServer.model_validate(item) for item in results]

    # ------------------------------------------------------------------ videos

    def create_video(self, req: VideoCreateRequest) -> VideoCreateResponse:
        resp = self._request(
            "POST",
            "/admin/videos/",
            json=req.model_dump(exclude_none=True),
        )
        return VideoCreateResponse.model_validate(resp.json())

    def complete_upload(self, video_id: int, req: CompleteUploadRequest) -> CompleteUploadResponse:
        resp = self._request(
            "POST",
            f"/admin/videos/{video_id}/complete-upload/",
            json=req.model_dump(exclude_none=True),
        )
        return CompleteUploadResponse.model_validate(resp.json())

    def verify_files(self, video_id: int) -> VerifyFilesResponse:
        resp = self._request("POST", f"/admin/videos/{video_id}/verify-files/")
        return VerifyFilesResponse.model_validate(resp.json())

    def get_videos(
        self,
        q: str = "",
        status: str = "",
        missing_language: str = "",
        missing_translations: bool = False,
        actor: int | None = None,
        offset: int = 0,
        limit: int = 50,
    ) -> VideoListResponse:
        params: dict[str, Any] = {"limit": limit, "offset": offset}
        if q:
            params["q"] = q
        if status:
            params["status"] = status
        if missing_language:
            params["missing_language"] = missing_language
        if missing_translations:
            params["missing_translations"] = "true"
        if actor is not None:
            params["actor"] = actor
        resp = self._request("GET", "/admin/videos/", params=params)
        return VideoListResponse.model_validate(resp.json())

    def get_video(self, video_id: int) -> VideoDetail:
        resp = self._request("GET", f"/admin/videos/{video_id}/")
        data = resp.json()
        if data.get("assets"):
            log.debug("video %s first asset raw: %s", video_id, data["assets"][0])
        return VideoDetail.model_validate(data)

    def patch_video(self, video_id: int, payload: dict) -> VideoDetail:
        resp = self._request("PATCH", f"/admin/videos/{video_id}/", json=payload)
        return VideoDetail.model_validate(resp.json())

    # ------------------------------------------------------------------ tags

    def get_tags(
        self,
        q: str = "",
        is_category: bool | None = None,
        kind: str | None = None,
        lang: str = "ru",
        missing_language: str = "",
        missing_translations: bool = False,
        limit: int = 200,
    ) -> list[TagItem]:
        params: dict[str, Any] = {"lang": lang, "limit": limit}
        if q:
            params["q"] = q
        if kind is not None:
            params["kind"] = kind
        elif is_category is not None:
            params["is_category"] = "true" if is_category else "false"
        if missing_language:
            params["missing_language"] = missing_language
        if missing_translations:
            params["missing_translations"] = "true"
        resp = self._request("GET", "/admin/tags/", params=params)
        return TagListResponse.model_validate(resp.json()).results

    def create_tag(self, payload: dict) -> TagItem:
        resp = self._request("POST", "/admin/tags/", json=payload)
        return TagItem.model_validate(resp.json())

    def patch_tag(self, tag_id: int, payload: dict) -> TagItem:
        resp = self._request("PATCH", f"/admin/tags/{tag_id}/", json=payload)
        return TagItem.model_validate(resp.json())

    # ------------------------------------------------------------------ actors

    def get_actors(
        self,
        q: str = "",
        lang: str = "ru",
        missing_language: str = "",
        missing_translations: bool = False,
        offset: int = 0,
        limit: int = 200,
    ) -> list[ActorItem]:
        params: dict[str, Any] = {"lang": lang, "limit": limit, "offset": offset}
        if q:
            params["q"] = q
        if missing_language:
            params["missing_language"] = missing_language
        if missing_translations:
            params["missing_translations"] = "true"
        resp = self._request("GET", "/admin/actors/", params=params)
        return ActorListResponse.model_validate(resp.json()).results

    def create_actor(self, payload: dict) -> ActorItem:
        resp = self._request("POST", "/admin/actors/", json=payload)
        return ActorItem.model_validate(resp.json())

    def patch_actor(self, actor_id: int, payload: dict) -> ActorItem:
        resp = self._request("PATCH", f"/admin/actors/{actor_id}/", json=payload)
        return ActorItem.model_validate(resp.json())

    # ------------------------------------------------------------------ studios

    def get_studios(self, q: str = "", lang: str = "ru", limit: int = 200) -> list[TagItem]:
        return self.get_tags(kind="studio", lang=lang, limit=limit, q=q)

    # ------------------------------------------------------------------ collections

    def get_collections(
        self,
        q: str = "",
        lang: str = "ru",
        is_active: bool | None = None,
        missing_language: str = "",
        missing_translations: bool = False,
        offset: int = 0,
        limit: int = 50,
    ) -> CollectionListResponse:
        params: dict[str, Any] = {"lang": lang, "limit": limit, "offset": offset}
        if q:
            params["q"] = q
        if is_active is not None:
            params["is_active"] = "true" if is_active else "false"
        if missing_language:
            params["missing_language"] = missing_language
        if missing_translations:
            params["missing_translations"] = "true"
        resp = self._request("GET", "/admin/collections/", params=params)
        return CollectionListResponse.model_validate(resp.json())

    def get_collection(self, collection_id: int) -> CollectionItem:
        resp = self._request("GET", f"/admin/collections/{collection_id}/")
        return CollectionItem.model_validate(resp.json())

    def create_collection(self, payload: dict) -> CollectionItem:
        resp = self._request("POST", "/admin/collections/", json=payload)
        return CollectionItem.model_validate(resp.json())

    def patch_collection(self, collection_id: int, payload: dict) -> CollectionItem:
        resp = self._request("PATCH", f"/admin/collections/{collection_id}/", json=payload)
        return CollectionItem.model_validate(resp.json())


def _raise_for_status(resp: httpx.Response) -> None:
    if resp.status_code >= 400:
        try:
            msg = resp.json()
        except Exception:
            msg = resp.text[:300]
        raise ApiError(resp.status_code, str(msg))
