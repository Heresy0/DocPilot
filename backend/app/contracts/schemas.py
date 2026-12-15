from datetime import date
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StringConstraints

from ..documents.ingest import MAX_OCR_PAGE_CHARACTERS

Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Number = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Kind = Literal["procurement", "service", "sales", "lease", "license", "confidentiality", "other"]
Money = Annotated[Decimal, Field(ge=0, max_digits=18, decimal_places=2, allow_inf_nan=False)]
Currency = Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")]


class RequestModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ContractCreate(RequestModel):
    library_id: UUID
    number: Number
    title: Label
    kind: Kind


class ContractEdit(RequestModel):
    title: Label
    kind: Kind


class ContractFields(RequestModel):
    party_a: Label | None = None
    party_b: Label | None = None
    amount: Money | None = None
    currency: Currency | None = None
    signed_on: date | None = None
    expires_on: date | None = None


class ContractFilters(RequestModel):
    kind: Kind | None = None
    library_id: UUID | None = None
    party: Label | None = None
    minimum_amount: Money | None = None
    currency: Currency | None = None
    expires_from: date | None = None
    expires_to: date | None = None


class ContractListFilters(ContractFilters):
    number: Number | None = None
    limit: int = Field(50, ge=1, le=100)
    offset: int = Field(0, ge=0)


class ContractCompare(ContractFilters):
    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=600)]
    contract_ids: list[UUID] | None = Field(None, min_length=1, max_length=100)
    version_id: UUID | None = None
    offset: int = Field(0, ge=0)


class AnalysisRequest(ContractCompare):
    previous_trace_id: UUID | None = None
    generate: StrictBool = False
    qwen_consent: StrictBool = False
    qwen_plan_consent: StrictBool = False
    page_plan_id: UUID | None = None


class FieldReview(RequestModel):
    field: Literal["party_a", "party_b", "amount", "currency", "signed_on", "expires_on", "kind", "number"]
    candidate_id: Annotated[str, StringConstraints(min_length=1, max_length=80)]
    action: Literal["confirm", "correct", "reject"] = "confirm"
    value: Label | None = None


class OcrPageReview(RequestModel):
    page: int = Field(ge=1, strict=True)
    text: Annotated[str, StringConstraints(strip_whitespace=True, max_length=MAX_OCR_PAGE_CHARACTERS)]


class OcrReview(RequestModel):
    pages: list[OcrPageReview] = Field(min_length=1, max_length=20)
