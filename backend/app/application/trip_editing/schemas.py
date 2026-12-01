from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class Change(BaseModel):
    model_config = ConfigDict(extra="allow")

    kind: str
    day: int
    stop_id: str | None = None
    before: dict[str, Any] | None = None
    after: dict[str, Any] | None = None


class ChangeWarning(BaseModel):
    model_config = ConfigDict(extra="allow")

    code: str
    severity: str = "warning"
    message: str
    stop_id: str | None = None
    day: int | None = None


class QualityDelta(BaseModel):
    model_config = ConfigDict(extra="allow")

    score_before: float | None = None
    score_after: float | None = None
    gates_passed: bool = True
    details: dict[str, Any] | None = None


class ChangeSet(BaseModel):
    model_config = ConfigDict(extra="allow")

    ok: bool = True
    summary: str
    revision: int = 0
    changes: list[Change] = Field(default_factory=list)
    warnings: list[ChangeWarning] = Field(default_factory=list)
    quality: QualityDelta | None = None
    undo_token: str | None = None
    document: Any | None = None

    def __iter__(self):
        yield self
        yield self.document
