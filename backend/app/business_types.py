"""Shared validation for stored reviews and historical access grants."""
from typing import Annotated

from pydantic import BaseModel, ConfigDict, StringConstraints


Identifier = Annotated[str, StringConstraints(strict=True, min_length=1, max_length=64,
    pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$")]


class BusinessRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
