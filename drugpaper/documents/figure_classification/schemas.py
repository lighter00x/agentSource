from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Category = Literal[
    "Synthetic_Scheme_Single",
    "Synthetic_Scheme_Multi",
    "SAR_Table",
    "Reported_Structures",
    "Molecular_Docking",
    "PROTAC_Architecture",
    "Metabolic_Pathway",
    "Pharmacophore_Model",
    "Property_Plot",
    "Other",
]
CATEGORIES: tuple[Category, ...] = (
    "Synthetic_Scheme_Single",
    "Synthetic_Scheme_Multi",
    "SAR_Table",
    "Reported_Structures",
    "Molecular_Docking",
    "PROTAC_Architecture",
    "Metabolic_Pathway",
    "Pharmacophore_Model",
    "Property_Plot",
    "Other",
)
ShortText = Annotated[str, Field(min_length=1, max_length=160)]
BlockRef = Annotated[str, Field(pattern=r"^blk:\d{1,6}:\d{1,6}$", max_length=32)]
BlobRef = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class StrictInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class FigureClassificationOutput(StrictInput):
    decision: Literal["classified", "uncertain"]
    primary_category: Category | None
    secondary_categories: list[Category] = Field(max_length=3)
    mixed_content: bool
    confidence: float = Field(ge=0, le=1)
    visual_evidence: list[ShortText] = Field(min_length=1, max_length=4)
    caption_evidence: list[ShortText] = Field(max_length=3)
    ambiguities: list[ShortText] = Field(max_length=4)
    image_quality: Literal["adequate", "limited", "unreadable"]

    @model_validator(mode="after")
    def consistent(self) -> FigureClassificationOutput:
        if (self.decision == "classified") != (self.primary_category is not None):
            raise ValueError("classified requires a category; uncertain requires null")
        if self.decision == "uncertain" and (not self.ambiguities or self.secondary_categories):
            raise ValueError("uncertain requires ambiguity and no secondary categories")
        if len(set(self.secondary_categories)) != len(self.secondary_categories):
            raise ValueError("duplicate secondary category")
        if "Other" in self.secondary_categories or self.primary_category in self.secondary_categories:
            raise ValueError("invalid secondary category")
        if self.secondary_categories and not self.mixed_content:
            raise ValueError("secondary categories require mixed_content")
        if self.image_quality == "unreadable" and self.decision != "uncertain":
            raise ValueError("unreadable image requires uncertain")
        return self

    def review_reasons(self) -> list[str]:
        reasons = []
        if self.decision == "uncertain":
            reasons.append("uncertain")
        if self.mixed_content:
            reasons.append("mixed_content")
        if self.image_quality != "adequate":
            reasons.append("image_quality")
        if self.confidence < 0.8:
            reasons.append("low_confidence")
        if self.ambiguities:
            reasons.append("ambiguities")
        return reasons


class CreateJob(StrictInput):
    request_id: str = Field(min_length=1, max_length=96)
    block_refs: list[BlockRef] | None = Field(default=None, min_length=1, max_length=1000)
    expected_layout_blob_ref: BlobRef | None = None
    force: bool = False


class ClassifyFigure(StrictInput):
    request_id: str = Field(min_length=1, max_length=96)
    block_ref: BlockRef
    expected_layout_blob_ref: BlobRef


class ListClassifications(StrictInput):
    block_ref: BlockRef | None = None
    job_id: str | None = Field(default=None, max_length=64)
    after: int = Field(default=-1, ge=-1)
    limit: int = Field(default=10, ge=1, le=20)
    primary_category: Category | None = None
    decision: Literal["classified", "uncertain"] | None = None
    review_required: bool | None = None


class InspectClassification(StrictInput):
    classification_id: str = Field(min_length=1, max_length=64)


class ClassificationError(Exception):
    def __init__(self, code: str, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.code, self.status = code, status
