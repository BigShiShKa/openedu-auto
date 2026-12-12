"""Validated, versioned data contracts for the provider and reference workflow."""

import time
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class PolyVSPError(Exception):
    """A bounded request, policy check or page parse failed."""


class CacheError(PolyVSPError):
    """Cache failed schema or integrity validation."""


class Model(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)


class Discipline(Model):
    title: str
    url: str


class Record(Model):
    question: str
    normalized_question: str
    raw_answer: str
    answers: list[str]
    normalized_answers: list[str] = Field(default_factory=list)
    question_html: str = ''
    answer_html: str = ''
    question_images: list[str] = Field(default_factory=list)
    answer_images: list[str] = Field(default_factory=list)
    links: list[str] = Field(default_factory=list)
    source_url: str
    row: int
    conflicting: bool = False
    duplicates: int = 0


class CourseData(Model):
    source_url: str
    title: str
    fetched_at: float = Field(default_factory=time.time, ge=0)
    records: list[Record]
    duplicate_count: int = Field(default=0, ge=0)
    invalid_count: int = Field(default=0, ge=0)
    from_cache: bool = False
    stale: bool = False


class MatchResult(Model):
    status: Literal['matched', 'review', 'unresolved'] = 'unresolved'
    record: Record | None = None
    method: str = 'none'
    similarity: float = 0
    runner_up: float = 0
    reason: str = ''


class Resolution(Model):
    status: Literal['resolved', 'unresolved'] = 'unresolved'
    question: str
    match: MatchResult = Field(default_factory=MatchResult)
    source: str = 'POLYVSP'
    answer: list[str] = Field(default_factory=list)
    composed: tuple[str, str | list[str]] | None = None
    reason: str = ''


class SessionStats(Model):
    total: int = 0
    exact: int = 0
    fuzzy: int = 0
    llm_answers: int = 0
    ambiguous: int = 0
    not_found: int = 0
    llm_calls: int = 0
    started_at: float = Field(default_factory=time.monotonic)
