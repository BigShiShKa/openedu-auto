import json
import os
from collections.abc import Mapping
from typing import Any, Literal, Self, TypedDict

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from errors import ConfigError
from src.providers.polyvsp.security import validate_source_url

Config = TypedDict(
    "Config",
    {
        "last-course": str,
        "openrouter-key": str,
        "openai-key": str,
        "openai-base-url": str,
        "openai-model": str,
        "consensus-models": list[str],
        "llm-backend": Literal['openai', 'codex'],
        "polyvsp-enabled": bool,
        "polyvsp-course-url": str,
        "polyvsp-cache-ttl-hours": float,
        "polyvsp-match-threshold": float,
        "polyvsp-review-threshold": float,
        "polyvsp-match-margin": float,
        "polyvsp-fallback-llm": bool,
        "polyvsp-review-only": bool,
        "polyvsp-timeout-seconds": float,
        "polyvsp-retries": int,
        "polyvsp-min-interval-seconds": float,
    },
    total=False
)

ConfigKeys = Literal["last-course", "openrouter-key", "openai-key", "openai-base-url",
"openai-model", "consensus-models", "polyvsp-enabled", "polyvsp-course-url", "polyvsp-cache-ttl-hours",
"polyvsp-match-threshold", "polyvsp-review-threshold", "polyvsp-match-margin", "polyvsp-fallback-llm",
"polyvsp-review-only", "polyvsp-timeout-seconds", "polyvsp-retries", "polyvsp-min-interval-seconds", "llm-backend"]


class PolyVSPSettings(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, allow_inf_nan=False, populate_by_name=True)

    enabled: bool = Field(default=False, alias='polyvsp-enabled')
    course_url: str = Field(default='https://polyvsp.ru/istrus2/', alias='polyvsp-course-url')
    cache_ttl_hours: float = Field(default=168, ge=0, alias='polyvsp-cache-ttl-hours')
    match_threshold: float = Field(default=95, ge=0, le=100, alias='polyvsp-match-threshold')
    review_threshold: float = Field(default=85, ge=0, le=100, alias='polyvsp-review-threshold')
    match_margin: float = Field(default=3, ge=0, le=100, alias='polyvsp-match-margin')
    fallback_llm: bool = Field(default=True, alias='polyvsp-fallback-llm')
    review_only: bool = Field(default=True, alias='polyvsp-review-only')
    timeout_seconds: float = Field(default=20, gt=0, le=120, alias='polyvsp-timeout-seconds')
    retries: int = Field(default=2, ge=0, le=5, alias='polyvsp-retries')
    min_interval_seconds: float = Field(default=1, ge=1, le=60, alias='polyvsp-min-interval-seconds')

    @field_validator('course_url')
    @classmethod
    def valid_url(cls, value: str) -> str:
        return validate_source_url(value)

    @model_validator(mode='after')
    def valid_thresholds(self) -> Self:
        if self.review_threshold > self.match_threshold:
            raise ValueError('Review threshold must not exceed match threshold')
        if not self.review_only:
            raise ValueError('Only reference/self-check mode is supported by this integration')
        return self


def get_polyvsp_settings(values: Mapping[str, Any] | None = None) -> PolyVSPSettings:
    fields = {k: v for k, v in (config if values is None else values).items() if k.startswith('polyvsp-')}
    try:
        return PolyVSPSettings.model_validate(fields)
    except ValidationError as error:
        names = ', '.join('.'.join(str(p) for p in e['loc']) or 'thresholds/review-only' for e in error.errors())
        raise ConfigError(f'Invalid POLYVSP settings: {names}') from None


def set_config(key: ConfigKeys, val):
    if key == 'llm-backend' and val not in {'openai', 'codex'}:
        raise ConfigError('llm-backend must be openai or codex')
    if key.startswith('polyvsp-'):
        get_polyvsp_settings({**config, key: val})
    config[key] = val

    with open(config_fn, 'w', encoding='utf-8') as f:
        json.dump(config, f)


def require_config_field(name: ConfigKeys):
    if name in config:
        return config[name]
    raise ConfigError(f"Config field '{name}' was not found")


userdata_dir = "userdata"
solutions_dir = os.path.join(userdata_dir, "solutions")
config_fn = os.path.join(userdata_dir, "config.json")
cache_fn = os.path.join(userdata_dir, "cache.json")
blocks_fn = os.path.join(userdata_dir, "blocks.json")
courses_fn = os.path.join(userdata_dir, "courses.json")
solved_fn = os.path.join(userdata_dir, "solved.json")
ignored_fn = os.path.join(userdata_dir, "ignored.json")
cookies_fn = os.path.join(userdata_dir, "cookies.json")
os.makedirs(solutions_dir, exist_ok=True)

config: Config
try:
    with open(config_fn, encoding='utf-8') as f:
        config = json.load(f)
except FileNotFoundError:
    config = {}
