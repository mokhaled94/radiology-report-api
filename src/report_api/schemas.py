from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class ReportIn(BaseModel):
    report: str = Field(
        min_length=20,
        max_length=20_000,
        description="De-identified radiology report text",
        examples=[
            "CT chest without contrast. Findings: 6 mm solid nodule in the right upper lobe. "
            "No pleural effusion. Heart size normal. Impression: Solitary pulmonary nodule."
        ],
    )


class Finding(BaseModel):
    description: str
    location: str | None = Field(description="Anatomical site, or null if not stated")
    status: Literal["present", "absent", "uncertain"]
    measurement: str | None = Field(description="Size exactly as written, or null")


class StructuredReport(BaseModel):
    """What the report says, with nothing added."""

    modality: str | None = Field(description="Imaging modality, or null if not stated")
    body_region: str | None
    findings: list[Finding]
    summary: str = Field(description="One or two plain sentences summarising the report")
    follow_up: str | None = Field(description="Follow-up the report itself recommends, or null")


class PredictionOut(BaseModel):
    id: int
    result: StructuredReport
    model: str
    cached: bool
    latency_ms: float


class HistoryItem(BaseModel):
    id: int
    created_at: datetime
    model: str
    cached: bool
    latency_ms: float
    result: StructuredReport
