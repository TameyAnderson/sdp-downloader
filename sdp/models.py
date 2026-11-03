"""Application component; no entry-point imports."""
from enum import StrEnum
from pydantic import BaseModel, ConfigDict, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class RuntimeSettings(BaseSettings):
    """New operational limits, validated once without loading or logging secrets."""
    model_config = SettingsConfigDict(env_prefix="SDP_", extra="ignore")
    queue_limit: int = Field(default=100, ge=1, le=10000)
    user_queue_limit: int = Field(default=10, ge=1, le=1000)
    history_limit: int = Field(default=100, ge=1, le=500)
    ffmpeg_concurrency: int = Field(default=2, ge=1, le=32)
    retention_seconds: int = Field(default=3600, ge=0, le=86400)
    retention_max_mb: int = Field(default=512, ge=0, le=10240)
    disk_reserve_mb: int = Field(default=64, ge=0, le=4096)


class DownloadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    initData: str = Field(default="", max_length=16384)
    url: str = Field(min_length=1, max_length=32768)
    mode: str = Field(default="video", pattern="^(video|audio)$")
    quality: int | None = Field(default=None, ge=0, le=4320)
    abr: int | None = Field(default=None, ge=0, le=320)

    @field_validator("quality", "abr", mode="before")
    @classmethod
    def auto_value(cls, value):
        return None if value == "" else value


class FailureKind(StrEnum):
    AUTH = "auth_required"
    UNAVAILABLE = "unavailable"
    RATE_LIMIT = "rate_limited"
    NETWORK = "network"
    EXTRACTOR = "extractor"
    RESOURCE = "resource"
    BOTCHECK = "botcheck"
    COOKIES = "cookies_broken"
    UNKNOWN = "unknown"


class FailureInfo(BaseModel):
    kind: FailureKind
    message_key: str
    retryable: bool


class JobView(BaseModel):
    model_config = ConfigDict(extra="allow")
    id: str
    user_id: int | None
    chat_id: int | None
    ts: float
    updated: float
    source: str
    mode: str
    status: str
    pct: float | None = None
    url: str | None = None
    failure: FailureInfo | None = None
    resolution: str | None = None
    silent: bool | None = None


class HistoryResponse(BaseModel):
    ok: bool
    jobs: list[JobView]
    next_before: float | None
    next_before_id: str | None


class DownloadResponse(BaseModel):
    ok: bool
    queued: int
    job_ids: list[str]


def jobs_openapi():
    """Contract for the new jobs API; legacy admin endpoints are not covered yet."""
    schemas = {}
    for model in (DownloadRequest, DownloadResponse, HistoryResponse):
        schema = model.model_json_schema(ref_template="#/components/schemas/{model}")
        schemas.update(schema.pop("$defs", {}))
        schemas[model.__name__] = schema
    def response(model):
        return {"description": "Success", "content": {"application/json": {
            "schema": {"$ref": "#/components/schemas/" + model}}}}
    paths = {
        "/api/download": {"post": {
            "description": "initData authentication is supplied in the JSON body.",
            "requestBody": {"required": True, "content": {"application/json": {
                "schema": {"$ref": "#/components/schemas/DownloadRequest"}}}},
            "responses": {"200": response("DownloadResponse"),
                          "400": {"description": "Invalid request"},
                          "403": {"description": "Authentication or access denied"},
                          "429": {"description": "Queue or request limit"}}}},
        "/api/history": {"get": {
            "security": [{"telegramInitData": []}],
            "parameters": [{"in": "query", "name": key, "schema": schema}
                           for key, schema in (("limit", {"type": "integer", "minimum": 1}),
                                               ("before", {"type": "number"}),
                                               ("before_id", {"type": "string"}),
                                               ("status", {"type": "string"}),
                                               ("q", {"type": "string"}))],
            "responses": {"200": response("HistoryResponse"),
                          "400": {"description": "Invalid cursor"},
                          "403": {"description": "Authentication or access denied"}}}},
    }
    for action in ("cancel", "retry"):
        paths["/api/jobs/{job_id}/" + action] = {"post": {
            "security": [{"telegramInitData": []}],
            "parameters": [{"in": "path", "name": "job_id", "required": True,
                            "schema": {"type": "string"}}],
            "responses": {"202": {"description": "Action accepted"},
                          "403": {"description": "Authentication or access denied"},
                          "404": {"description": "No accessible job"},
                          "409": {"description": "Job state does not allow this action"},
                          "429": {"description": "Queue or request limit"}}}}
    paths["/api/jobs/{job_id}/retry"]["post"]["requestBody"] = {
        "description": "Explicit acknowledgement when a previous delivery may have succeeded.",
        "content": {"application/json": {"schema": {"type": "object", "properties": {
            "confirm_duplicate_risk": {"type": "boolean", "default": False}}}}}}
    return {"openapi": "3.1.0", "info": {"title": "SDP Jobs API", "version": "1.0.0"},
            "paths": paths, "components": {"schemas": schemas, "securitySchemes": {
                "telegramInitData": {"type": "apiKey", "in": "header", "name": "X-Telegram-Init-Data"}}}}
