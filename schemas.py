from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


ConfidenceLevel = Literal["High", "Medium", "Low"]
HiringOutlook = Literal["Favourable", "Competitive", "Hard to fill"]


class MarketInsight(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dimension: Literal["Demand and volume", "Compensation", "Skills"]
    finding: str
    confidence: ConfidenceLevel
    postings_count: int = Field(ge=0)


class CompensationSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    currency: str
    period: str
    minimum: float | None = None
    maximum: float | None = None
    median: float | None = None
    percentile_25: float | None = None
    percentile_75: float | None = None
    salary_disclosed_postings: int = Field(ge=0)
    salary_disclosure_percentage: float = Field(ge=0, le=100)


class MarketRecommendation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    suggested_job_title: str
    recommended_salary_band: str
    recommended_skills: list[str]
    hiring_outlook: HiringOutlook
    hiring_outlook_explanation: str


class MarketBrief(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: str
    insights: list[MarketInsight]
    total_relevant_postings: int = Field(ge=0)
    recent_postings: int = Field(ge=0)
    top_hiring_employers: list[str]
    compensation: CompensationSummary
    recommendation: MarketRecommendation
    run_notes: list[str]
    assumptions_and_limitations: list[str]
