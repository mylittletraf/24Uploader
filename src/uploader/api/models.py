from __future__ import annotations

from typing import Any

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator


class Translation(BaseModel):
    language: str
    title: str = ""
    slug: str = ""
    description: str = ""


class StorageServer(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: int
    name: str = ""
    backend: str = ""
    priority: int = 0
    health_status: str = ""
    is_writable: bool = True
    capacity_limit_gb: float = 0.0
    used_gb: float = Field(default=0.0, validation_alias=AliasChoices("used_space_gb", "used"))
    reserved_gb: float = Field(default=0.0, validation_alias=AliasChoices("reserved_space_gb", "reserved"))
    upload_host: str = ""
    upload_port: int = 22
    upload_path: str = ""
    public_base_url: str = ""
    type: str = "video"

    @property
    def free_gb(self) -> float:
        return max(0.0, self.capacity_limit_gb - self.used_gb - self.reserved_gb)


class VideoCreateRequest(BaseModel):
    external_id: str
    duration: int
    video_storage_id: int
    image_storage_id: int | None = None
    tags: list[int] = Field(default_factory=list)
    categories: list[int] = Field(default_factory=list)
    studios: list[int] = Field(default_factory=list)
    actors: list[int] = Field(default_factory=list)
    estimated_video_size_bytes: int = 0
    estimated_images_size_bytes: int = 0
    translations: list[dict] = Field(default_factory=list)
    is_publish: bool = False
    is_vertical: bool = False


class ExpectedFiles(BaseModel):
    video_storage: list[str] = Field(default_factory=list)
    image_storage: list[str] = Field(default_factory=list)


class VideoStorageInfo(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: int
    backend: str
    name: str = ""
    public_base_url: str = ""
    upload_host: str = ""
    upload_port: int = 22
    upload_path: str = ""


class VideoCreateResponse(BaseModel):
    id: int
    external_id: str
    status: str
    storage_path: str
    video_storage: VideoStorageInfo
    image_storage: VideoStorageInfo | None = None
    expected_files: ExpectedFiles = Field(default_factory=ExpectedFiles)


class RenditionInfo(BaseModel):
    quality: str
    format: str = "mp4"
    filename: str
    width: int
    height: int
    size_bytes: int
    duration: int
    bitrate: int


class AssetInfo(BaseModel):
    kind: str
    filename: str
    relative_path: str
    size_bytes: int = 0
    width: int = 0
    height: int = 0
    sort_order: int = 0


class CompleteUploadRequest(BaseModel):
    renditions: list[RenditionInfo] = Field(default_factory=list)
    assets: list[AssetInfo] = Field(default_factory=list)
    is_publish: bool = False
    is_vertical: bool | None = None


class CompleteUploadResponse(BaseModel):
    id: int
    status: str
    message: str = ""
    missing_files: list[str] = Field(default_factory=list)


class VerifyFilesResponse(BaseModel):
    id: int
    status: str
    missing_files: list[str] = Field(default_factory=list)


class TagTranslation(BaseModel):
    language: str
    name: str = ""
    slug: str = ""
    description: str = ""
    aliases: list[str] = Field(default_factory=list)
    faq: list[dict] = Field(default_factory=list)


class TagItem(BaseModel):
    id: int
    uuid: str | None = None
    external_id: str | None = None
    is_category: bool = False
    is_studio: bool = False
    is_country: bool = False
    is_body_type: bool = False
    is_bra_size: bool = False
    is_boobs_type: bool = False
    is_hair_color: bool = False
    is_eye_color: bool = False
    is_ethnicity: bool = False
    is_active: bool = True
    is_indexable: bool = True
    sort_order: int = 0
    videos_count: int = 0
    aliases: list[str] = Field(default_factory=list)
    preview_image: str | None = None
    preview_image_path: str | None = None
    og_image_path: str | None = None
    image_storage_id: int | None = None
    name: str = ""
    slug: str = ""
    translations: list[TagTranslation] = Field(default_factory=list)

    @field_validator("name", "slug", mode="before")
    @classmethod
    def _none_to_empty(cls, v: object) -> object:
        return "" if v is None else v


class TagListResponse(BaseModel):
    count: int
    next: str | None = None
    previous: str | None = None
    results: list[TagItem] = Field(default_factory=list)


class ActorTranslation(BaseModel):
    language: str
    name: str = ""
    slug: str = ""
    bio: str = ""
    short_bio: str = ""
    aliases: list[str] = Field(default_factory=list)


class CommonTagLabel(BaseModel):
    uuid: str | None = None
    name: str = ""
    slug: str = ""


class ActorItem(BaseModel):
    id: int
    uuid: str | None = None
    external_id: str | None = None
    gender: str = "unknown"
    birth_date: str | None = None
    birth_place: str = ""
    career_start_year: int | None = None
    career_end_year: int | None = None
    height: int | None = None
    weight: int | None = None
    wikidata_id: str = ""
    external_links: list[str] = Field(default_factory=list)
    is_indexable: bool = True
    aliases: list[str] = Field(default_factory=list)
    is_active: bool = True
    videos_count: int = 0
    photo: str | None = None
    cover_image: str | None = None
    photo_path: str | None = None
    cover_path: str | None = None
    og_image_path: str | None = None
    image_storage_id: int | None = None
    country_id: int | None = None
    body_type_id: int | None = None
    bra_size_id: int | None = None
    boobs_type_id: int | None = None
    hair_color_id: int | None = None
    eye_color_id: int | None = None
    ethnicity_id: int | None = None
    measurements: str = ""
    piercings: str = ""
    has_tattoos: bool = False
    common_tags: list[CommonTagLabel] = Field(default_factory=list)
    name: str = ""
    slug: str = ""
    translations: list[ActorTranslation] = Field(default_factory=list)


class ActorListResponse(BaseModel):
    count: int
    next: str | None = None
    previous: str | None = None
    results: list[ActorItem] = Field(default_factory=list)


# ---- Collections (SeoCollection) -----------------------------------------

class CollectionTranslation(BaseModel):
    language: str
    title: str = ""
    slug: str = ""
    h1: str = ""
    seo_title: str = ""
    seo_description: str = ""
    short_description: str = ""
    content: str = ""


class CollectionItem(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: int
    uuid: str | None = None
    is_active: bool = False
    is_indexable: bool = True
    published_at: str | None = None
    sort_order: int = 0
    sort_mode: str = "newest"
    image_storage_id: int | None = None
    cover_image_path: str | None = None
    og_image_path: str | None = None
    cover_video_id: int | None = None
    canonical_url: str = ""
    meta_robots: str = ""
    priority: float = 0.5
    changefreq: str = "weekly"
    created_at: str = ""
    updated_at: str = ""
    # M2M composition (id lists; PATCH replaces the whole set)
    include_tags: list[int] = Field(default_factory=list)
    exclude_tags: list[int] = Field(default_factory=list)
    include_actors: list[int] = Field(default_factory=list)
    exclude_actors: list[int] = Field(default_factory=list)
    pinned_videos: list[int] = Field(default_factory=list)
    # read-only (assembled by API)
    videos_count: int = 0
    cover_image: str | None = None
    og_image: str | None = None
    cover_poster: dict | None = None
    missing_languages: list[str] = Field(default_factory=list)
    translations: list[CollectionTranslation] = Field(default_factory=list)
    # Flat title/slug for the chosen language (may be null when missing).
    name: str = Field(default="", validation_alias=AliasChoices("name", "title"))
    slug: str = ""

    @field_validator("name", "slug", mode="before")
    @classmethod
    def _none_to_empty(cls, v: object) -> object:
        return "" if v is None else v


class CollectionListResponse(BaseModel):
    count: int
    next: str | None = None
    previous: str | None = None
    results: list[CollectionItem] = Field(default_factory=list)


# ---- Video list / detail (bulk-uploader-v2 spec) -------------------------

class VideoListItem(BaseModel):
    id: int
    uuid: str | None = None
    external_id: str | None = None
    status: str = ""
    is_publish: bool = False
    duration: int = 0
    published_at: str | None = None
    created_at: str = ""
    title: str = ""


class VideoListResponse(BaseModel):
    count: int
    next: str | None = None
    previous: str | None = None
    results: list[VideoListItem] = Field(default_factory=list)


class VideoRenditionDetail(BaseModel):
    quality: str = ""
    format: str = ""
    filename: str = ""
    width: int = 0
    height: int = 0
    size_bytes: int = 0
    duration: int = 0
    bitrate: int = 0


class VideoAssetDetail(BaseModel):
    kind: str = ""
    filename: str = ""
    relative_path: str = ""
    width: int = 0
    height: int = 0
    sort_order: int = 0
    url: str = ""


class VideoTagRef(BaseModel):
    id: int
    is_category: bool = False
    name: str = ""


class VideoActorRef(BaseModel):
    id: int
    name: str = ""


class VideoDetail(BaseModel):
    id: int
    uuid: str | None = None
    external_id: str | None = None
    status: str = ""
    is_publish: bool = False
    duration: int = 0
    storage_path: str = ""
    video_storage_id: int | None = None
    image_storage_id: int | None = None
    translations: list[Translation] = Field(default_factory=list)
    renditions: list[VideoRenditionDetail] = Field(default_factory=list)
    assets: list[VideoAssetDetail] = Field(default_factory=list)
    tags: list[VideoTagRef] = Field(default_factory=list)
    actors: list[VideoActorRef] = Field(default_factory=list)
    created_at: str = ""

    @property
    def poster_url(self) -> str | None:
        for a in self.assets:
            if a.kind == "poster" and a.url:
                return a.url
        return None

    @property
    def title(self) -> str:
        for t in self.translations:
            if t.language == "ru":
                return t.title
        return self.translations[0].title if self.translations else f"Video {self.id}"
