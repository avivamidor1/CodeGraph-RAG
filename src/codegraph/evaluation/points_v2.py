"""Key points v2 (Eval 2, E2.3): judge-v1's key points with a reviewed list of changes.

``release/key-points-v2.yaml`` holds only the changes, each with the v1 text it changes, the
rule and the reason, so the file is the change list the user reviews. The v1 files are not
edited; ``apply_edits`` builds the v2 points from both and refuses an edit whose ``was`` is not
v1's text. A question without an entry keeps its v1 points.
"""

import hashlib
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from codegraph.evaluation.dataset import DatasetError
from codegraph.evaluation.judge import KeyPoints, Role

POINTS_V2_FILE = Path("release") / "key-points-v2.yaml"
POINTS_V2_FORMAT = 2


class NewPoint(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    role: Role
    text: str


class PointEdit(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    point: int = Field(ge=0)  # the v1 point's number
    was: str
    drop: bool = False
    role: Role | None = None
    text: str | None = None
    split: NewPoint | None = None  # the rest of the v1 point, as a point of its own after it
    rule: Literal["count", "absence", "not_asked", "asked", "correction"]
    reason: str = Field(min_length=1)

    @model_validator(mode="after")
    def _one_change(self) -> "PointEdit":
        if self.drop == (self.role is not None or self.text is not None):
            raise ValueError("an edit either drops the point or changes its role or text")
        if self.split is not None and self.text is None:
            raise ValueError("a split point needs the text that stays")
        return self


class ReferenceEdit(BaseModel):
    """A reference answer found wrong against the code; v1's stays in its frozen file."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    was_sha256: str  # v1's reference answer
    text: str = Field(min_length=1)
    reason: str = Field(min_length=1)


class QuestionEdits(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    reference: ReferenceEdit | None = None
    edits: tuple[PointEdit, ...] = ()
    absence_point: int | None = None  # a v1 point's number: "FastAPI does not provide this"
    must_not_claim: tuple[str, ...] = ()


class PointsV2File(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    format: int
    reviewed_by: str | None
    questions: dict[str, QuestionEdits]


class PointV2(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    role: Role
    text: str
    v1: int | None = None  # the v1 point it comes from
    absence: bool = False


class PointsV2(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    reference_sha256: str
    points: tuple[PointV2, ...] = Field(min_length=1)
    must_not_claim: tuple[str, ...] = ()
    reference: str | None = None  # the corrected reference answer, when v1's is wrong

    @model_validator(mode="after")
    def _essential(self) -> "PointsV2":
        if not any(p.role == "essential" for p in self.points):
            raise ValueError("no essential point is left")
        return self


def read_edits(dataset_root: Path) -> PointsV2File:
    path = dataset_root / POINTS_V2_FILE
    try:
        data = PointsV2File.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    except (yaml.YAMLError, ValidationError) as err:
        raise DatasetError(f"{path}: not a valid points file: {err}") from err
    if data.format != POINTS_V2_FORMAT:
        raise DatasetError(f"{path}: format {data.format}, expected {POINTS_V2_FORMAT}")
    return data


def apply_edits(v1: Mapping[str, KeyPoints], file: PointsV2File) -> dict[str, PointsV2]:
    """Every question's v2 points; a ``DatasetError`` names every edit that does not fit."""
    problems = [f"{qid}: no v1 points" for qid in file.questions if qid not in v1]
    out: dict[str, PointsV2] = {}
    for qid, kp in v1.items():
        q = file.questions.get(qid, QuestionEdits())
        if q.reference is not None and q.reference.was_sha256 != kp.reference_sha256:
            problems.append(f"{qid}: the corrected reference is not v1's")
        by_point: dict[int, PointEdit] = {}
        for edit in q.edits:
            if edit.point >= len(kp.points) or kp.points[edit.point].text != edit.was:
                problems.append(f"{qid}: point {edit.point} is not {edit.was!r} in v1")
            if edit.point in by_point:
                problems.append(f"{qid}: point {edit.point} is edited twice")
            by_point[edit.point] = edit
        points = []
        for i, p in enumerate(kp.points):
            found = by_point.get(i)
            if found is not None and found.drop:
                if q.absence_point == i:
                    problems.append(f"{qid}: the absence point is dropped")
                continue
            points.append(
                PointV2(
                    role=(found.role if found else None) or p.role,
                    text=(found.text if found else None) or p.text,
                    v1=i,
                    absence=q.absence_point == i,
                )
            )
            if found is not None and found.split is not None:
                points.append(PointV2(role=found.split.role, text=found.split.text, v1=i))
        try:
            out[qid] = PointsV2(
                reference_sha256=kp.reference_sha256,
                points=tuple(points),
                must_not_claim=q.must_not_claim,
                reference=q.reference.text if q.reference else None,
            )
        except ValidationError as err:
            problems.append(f"{qid}: {err}")
    if problems:
        raise DatasetError("the v2 key points do not fit v1's:\n  " + "\n  ".join(problems))
    return out


def digest(points: Mapping[str, PointsV2], only: Sequence[str] | None = None) -> str:
    wanted = sorted(points if only is None else set(only))
    text = json.dumps({q: points[q].model_dump(mode="json") for q in wanted}, sort_keys=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
