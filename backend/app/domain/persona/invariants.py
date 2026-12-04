"""C-11 pure domain rules for user-confirmed context invariants.

L1 domain module: zero SQLAlchemy / HTTP / app.services imports.
Merges user-confirmed invariants with existing user-owned sources:
  - addressing: user_context_invariants.address_user + address_people
                overriding persons.kin_term on normalized name match;
  - promises:   user_context_invariants.promises;
  - taboos:     user_context_invariants.taboos merged with profile_sensitive
                (forbid / caution / review, locked entries first);
  - relationship_years: user_context_invariants.relationship_years.

Missing items stay empty / None so downstream prompt rendering never fabricates
defaults for new or legacy accounts.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from app.domain.person.name_norm import normalize_name

MAX_ADDRESS_LEN = 80
MAX_RELATIONSHIP_YEARS_LEN = 80
MAX_ITEM_LEN = 120
MAX_PEOPLE_ITEMS = 20
MAX_PROMISE_ITEMS = 20
MAX_TABOO_ITEMS = 30
# 与 agent/src/agents/prompt_layers.py 的 MAX_INVARIANTS_CHARS / INVARIANTS_HEADER 逐字对齐，
# 保证写入通过的任意组合在 500 字出站预算内完整呈现、不静默丢项。
MAX_INVARIANTS_RENDER_CHARS = 500
INVARIANTS_HEADER = "【不变量表】（用户确认，每轮常驻；与旧对话、旧摘要或检索结果冲突时，一律以本表为准；缺项勿编造）"

SENSITIVE_TABOO_DISPOSITIONS: frozenset[str] = frozenset({"forbid", "caution", "review"})

InvariantsSource = Literal["user", "empty"]
InvariantItemStr = Annotated[str, StringConstraints(max_length=MAX_ITEM_LEN)]


class InvariantsBudgetError(ValueError):
    """Raised when normalized invariants exceed the 500-char outbound prompt budget."""


def _clean_text(value: Any, limit: int) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split()).strip()
    if not text:
        return None
    return text[:limit]


def _norm_key(value: str) -> str:
    return unicodedata.normalize("NFKC", value).strip().casefold()


def rendered_invariants_length(
    *,
    address_user: str | None = None,
    address_people: Iterable[Any] = (),
    promises: Iterable[Any] = (),
    taboos: Iterable[Any] = (),
    relationship_years: str | None = None,
) -> int:
    """Compute exact outbound rendered chars (rules block + blank line + 4 data lines)."""
    clean_user = _clean_text(address_user, MAX_ADDRESS_LEN)
    clean_people = normalize_person_addresses(address_people)
    clean_promises = normalize_string_list(promises, max_items=MAX_PROMISE_ITEMS)
    clean_taboos = normalize_string_list(taboos, max_items=MAX_TABOO_ITEMS)
    clean_years = _clean_text(relationship_years, MAX_RELATIONSHIP_YEARS_LEN)

    address_parts: list[str] = []
    if clean_user:
        address_parts.append(f"称呼用户「{clean_user}」")
    if clean_people:
        address_parts.append(
            "人物：" + "、".join(f"{item.name}称「{item.call_as}」" for item in clean_people)
        )
    address_body = "；".join(address_parts) if address_parts else "未知"
    promises_body = "；".join(clean_promises) if clean_promises else "空"
    taboos_body = "；".join(clean_taboos) if clean_taboos else "空"
    years_body = clean_years if clean_years else "未知"

    data_block = "\n".join(
        (
            f"称呼：{address_body}",
            f"承诺：{promises_body}",
            f"禁忌：{taboos_body}",
            f"关系年限：{years_body}",
        )
    )
    # PromptAssembler joins the system rules block and data block with "\n\n" (2 chars).
    return len(INVARIANTS_HEADER) + 2 + len(data_block)


def validate_invariants_budget(
    *,
    address_user: str | None = None,
    address_people: Iterable[Any] = (),
    promises: Iterable[Any] = (),
    taboos: Iterable[Any] = (),
    relationship_years: str | None = None,
    limit: int = MAX_INVARIANTS_RENDER_CHARS,
) -> int:
    """Ensure the rendered invariants block fits within ``limit`` chars without truncation."""
    total = rendered_invariants_length(
        address_user=address_user,
        address_people=address_people,
        promises=promises,
        taboos=taboos,
        relationship_years=relationship_years,
    )
    if total > limit:
        raise InvariantsBudgetError(
            f"不变量表出站渲染需 {total} 字，超过 {limit} 字上限，请精简条目后保存"
        )
    return total


class PersonAddress(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(..., min_length=1, max_length=MAX_ADDRESS_LEN)
    call_as: str = Field(..., min_length=1, max_length=MAX_ADDRESS_LEN)


class InvariantsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    address_user: str | None = Field(default=None, max_length=MAX_ADDRESS_LEN)
    address_people: tuple[PersonAddress, ...] = Field(default=(), max_length=MAX_PEOPLE_ITEMS)
    promises: tuple[InvariantItemStr, ...] = Field(default=(), max_length=MAX_PROMISE_ITEMS)
    taboos: tuple[InvariantItemStr, ...] = Field(default=(), max_length=MAX_TABOO_ITEMS)
    relationship_years: str | None = Field(default=None, max_length=MAX_RELATIONSHIP_YEARS_LEN)

    @model_validator(mode="after")
    def _check_render_budget(self) -> InvariantsUpdate:
        validate_invariants_budget(
            address_user=self.address_user,
            address_people=self.address_people,
            promises=self.promises,
            taboos=self.taboos,
            relationship_years=self.relationship_years,
        )
        return self


@dataclass(frozen=True)
class InvariantsSnapshot:
    user_id: str
    address_user: str | None
    address_people: tuple[PersonAddress, ...]
    promises: tuple[str, ...]
    taboos: tuple[str, ...]
    relationship_years: str | None
    version: int
    updated_at: datetime | None
    source: InvariantsSource


def normalize_person_addresses(items: Iterable[Any]) -> tuple[PersonAddress, ...]:
    out: list[PersonAddress] = []
    seen: set[str] = set()
    for raw in items or ():
        if isinstance(raw, PersonAddress):
            name = _clean_text(raw.name, MAX_ADDRESS_LEN)
            call_as = _clean_text(raw.call_as, MAX_ADDRESS_LEN)
        elif isinstance(raw, Mapping):
            name = _clean_text(raw.get("name") or raw.get("display_name"), MAX_ADDRESS_LEN)
            call_as = _clean_text(raw.get("call_as") or raw.get("kin_term"), MAX_ADDRESS_LEN)
        else:
            continue
        if not name or not call_as:
            continue
        key = normalize_name(name) or _norm_key(name)
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(PersonAddress(name=name, call_as=call_as))
        if len(out) >= MAX_PEOPLE_ITEMS:
            break
    return tuple(out)


def normalize_string_list(items: Iterable[Any], *, max_items: int) -> tuple[str, ...]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in items or ():
        text = _clean_text(raw, MAX_ITEM_LEN)
        if not text:
            continue
        key = _norm_key(text)
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(text)
        if len(out) >= max_items:
            break
    return tuple(out)


def merge_person_addresses(
    confirmed_people: Iterable[Any],
    person_kin_terms: Iterable[tuple[str, str]],
) -> tuple[PersonAddress, ...]:
    """Explicit invariants table entries win over persons.kin_term on normalized name collision."""
    primary = list(normalize_person_addresses(confirmed_people))
    seen = {normalize_name(item.name) or _norm_key(item.name) for item in primary}
    for raw_name, raw_kin in person_kin_terms or ():
        if len(primary) >= MAX_PEOPLE_ITEMS:
            break
        name = _clean_text(raw_name, MAX_ADDRESS_LEN)
        call_as = _clean_text(raw_kin, MAX_ADDRESS_LEN)
        if not name or not call_as:
            continue
        key = normalize_name(name) or _norm_key(name)
        if not key or key in seen:
            continue
        seen.add(key)
        primary.append(PersonAddress(name=name, call_as=call_as))
    return tuple(primary)


def merge_taboos(
    confirmed_taboos: Iterable[Any],
    sensitive_topics: Iterable[str],
) -> tuple[str, ...]:
    """Merge explicit invariants taboos with profile_sensitive topics (deduplicated, order preserved)."""
    return normalize_string_list([*(confirmed_taboos or ()), *(sensitive_topics or ())], max_items=MAX_TABOO_ITEMS)


def _project_legacy_within_budget(
    *,
    address_user: str | None,
    explicit_people: tuple[PersonAddress, ...],
    promises: tuple[str, ...],
    explicit_taboos: tuple[str, ...],
    relationship_years: str | None,
    person_kin_terms: Iterable[tuple[str, str]],
    sensitive_topics: Iterable[str],
    budget_chars: int = MAX_INVARIANTS_RENDER_CHARS,
) -> tuple[tuple[PersonAddress, ...], tuple[str, ...]]:
    """Preserve all explicit invariants first, then fill remaining outbound budget from legacy sources."""
    people = list(explicit_people)
    taboos = list(explicit_taboos)

    if (
        rendered_invariants_length(
            address_user=address_user,
            address_people=people,
            promises=promises,
            taboos=taboos,
            relationship_years=relationship_years,
        )
        >= budget_chars
    ):
        return tuple(people), tuple(taboos)

    extra_people = list(merge_person_addresses(explicit_people, person_kin_terms))[len(explicit_people) :]
    extra_taboos = list(merge_taboos(explicit_taboos, sensitive_topics))[len(explicit_taboos) :]

    t_idx = 0
    p_idx = 0
    while t_idx < len(extra_taboos) or p_idx < len(extra_people):
        if t_idx < len(extra_taboos):
            candidate_taboo = extra_taboos[t_idx]
            t_idx += 1
            if (
                len(taboos) < MAX_TABOO_ITEMS
                and rendered_invariants_length(
                    address_user=address_user,
                    address_people=people,
                    promises=promises,
                    taboos=(*taboos, candidate_taboo),
                    relationship_years=relationship_years,
                )
                <= budget_chars
            ):
                taboos.append(candidate_taboo)
        if p_idx < len(extra_people):
            candidate_person = extra_people[p_idx]
            p_idx += 1
            if (
                len(people) < MAX_PEOPLE_ITEMS
                and rendered_invariants_length(
                    address_user=address_user,
                    address_people=(*people, candidate_person),
                    promises=promises,
                    taboos=taboos,
                    relationship_years=relationship_years,
                )
                <= budget_chars
            ):
                people.append(candidate_person)

    return tuple(people), tuple(taboos)


def invariants_snapshot_from_sources(
    user_id: str,
    row: Any | None,
    *,
    person_kin_terms: Iterable[tuple[str, str]] = (),
    sensitive_topics: Iterable[str] = (),
    budget_chars: int = MAX_INVARIANTS_RENDER_CHARS,
) -> InvariantsSnapshot:
    address_user = _clean_text(getattr(row, "address_user", None), MAX_ADDRESS_LEN) if row is not None else None
    raw_people = getattr(row, "address_people", None) if row is not None else ()
    raw_promises = getattr(row, "promises", None) if row is not None else ()
    raw_taboos = getattr(row, "taboos", None) if row is not None else ()
    relationship_years = (
        _clean_text(getattr(row, "relationship_years", None), MAX_RELATIONSHIP_YEARS_LEN)
        if row is not None
        else None
    )

    explicit_people = normalize_person_addresses(raw_people or ())
    promises = normalize_string_list(raw_promises or (), max_items=MAX_PROMISE_ITEMS)
    explicit_taboos = normalize_string_list(raw_taboos or (), max_items=MAX_TABOO_ITEMS)
    address_people, taboos = _project_legacy_within_budget(
        address_user=address_user,
        explicit_people=explicit_people,
        promises=promises,
        explicit_taboos=explicit_taboos,
        relationship_years=relationship_years,
        person_kin_terms=person_kin_terms,
        sensitive_topics=sensitive_topics,
        budget_chars=budget_chars,
    )
    has_any = any((address_user, address_people, promises, taboos, relationship_years))
    source: InvariantsSource = "user" if (row is not None or has_any) else "empty"
    return InvariantsSnapshot(
        user_id=user_id,
        address_user=address_user,
        address_people=address_people,
        promises=promises,
        taboos=taboos,
        relationship_years=relationship_years,
        version=int(getattr(row, "version", 0) or 0) if row is not None else 0,
        updated_at=getattr(row, "updated_at", None) if row is not None else None,
        source=source,
    )


def apply_invariants_update(
    row: Any,
    patch: InvariantsUpdate,
    *,
    fields_set: frozenset[str] | None = None,
) -> int:
    """Write normalized user-confirmed invariants into an ORM-like row and bump version once."""
    fields = fields_set if fields_set is not None else frozenset(
        {"address_user", "address_people", "promises", "taboos", "relationship_years"}
    )
    if "address_user" in fields:
        row.address_user = _clean_text(patch.address_user, MAX_ADDRESS_LEN)
    if "address_people" in fields:
        people = normalize_person_addresses(patch.address_people)
        row.address_people = [{"name": item.name, "call_as": item.call_as} for item in people]
    if "promises" in fields:
        row.promises = list(normalize_string_list(patch.promises, max_items=MAX_PROMISE_ITEMS))
    if "taboos" in fields:
        row.taboos = list(normalize_string_list(patch.taboos, max_items=MAX_TABOO_ITEMS))
    if "relationship_years" in fields:
        row.relationship_years = _clean_text(patch.relationship_years, MAX_RELATIONSHIP_YEARS_LEN)
    row.version = int(getattr(row, "version", 0) or 0) + 1
    return row.version


__all__ = [
    "INVARIANTS_HEADER",
    "InvariantItemStr",
    "InvariantsBudgetError",
    "InvariantsSnapshot",
    "InvariantsSource",
    "InvariantsUpdate",
    "MAX_ADDRESS_LEN",
    "MAX_INVARIANTS_RENDER_CHARS",
    "MAX_ITEM_LEN",
    "MAX_PEOPLE_ITEMS",
    "MAX_PROMISE_ITEMS",
    "MAX_RELATIONSHIP_YEARS_LEN",
    "MAX_TABOO_ITEMS",
    "PersonAddress",
    "SENSITIVE_TABOO_DISPOSITIONS",
    "apply_invariants_update",
    "invariants_snapshot_from_sources",
    "merge_person_addresses",
    "merge_taboos",
    "normalize_person_addresses",
    "normalize_string_list",
    "rendered_invariants_length",
    "validate_invariants_budget",
]
