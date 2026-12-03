"""C-11 invariants API schemas (GET/PUT/PATCH /api/v1/persona/invariants)."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.domain.persona.invariants import (
    MAX_ADDRESS_LEN,
    MAX_ITEM_LEN,
    MAX_PEOPLE_ITEMS,
    MAX_PROMISE_ITEMS,
    MAX_RELATIONSHIP_YEARS_LEN,
    MAX_TABOO_ITEMS,
)


class PersonAddressItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1, max_length=MAX_ADDRESS_LEN)
    call_as: str = Field(..., min_length=1, max_length=MAX_ADDRESS_LEN)


class InvariantsUpdateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    address_user: str | None = Field(default=None, max_length=MAX_ADDRESS_LEN)
    address_people: list[PersonAddressItem] = Field(default_factory=list, max_length=MAX_PEOPLE_ITEMS)
    promises: list[str] = Field(default_factory=list, max_length=MAX_PROMISE_ITEMS)
    taboos: list[str] = Field(default_factory=list, max_length=MAX_TABOO_ITEMS)
    relationship_years: str | None = Field(default=None, max_length=MAX_RELATIONSHIP_YEARS_LEN)


class InvariantsPatchIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    address_user: str | None = Field(default=None, max_length=MAX_ADDRESS_LEN)
    address_people: list[PersonAddressItem] | None = Field(default=None, max_length=MAX_PEOPLE_ITEMS)
    promises: list[str] | None = Field(default=None, max_length=MAX_PROMISE_ITEMS)
    taboos: list[str] | None = Field(default=None, max_length=MAX_TABOO_ITEMS)
    relationship_years: str | None = Field(default=None, max_length=MAX_RELATIONSHIP_YEARS_LEN)


class InvariantsOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_id: str
    address_user: str | None = None
    address_people: tuple[PersonAddressItem, ...] = ()
    promises: tuple[str, ...] = ()
    taboos: tuple[str, ...] = ()
    relationship_years: str | None = None
    version: int = 0
    updated_at: datetime | None = None
    source: str


__all__ = [
    "InvariantsOut",
    "InvariantsPatchIn",
    "InvariantsUpdateIn",
    "MAX_ITEM_LEN",
    "PersonAddressItem",
]
