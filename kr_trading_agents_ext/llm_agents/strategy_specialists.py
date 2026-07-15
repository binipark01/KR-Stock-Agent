from __future__ import annotations

from typing import Final, TypeAlias

from .strategy_catalog import ChecklistItem, CANONICAL_STRATEGY_TECHNIQUES, SPECIALIST_FAMILIES, StrategySpecialistFamily, StrategyTechnique

JsonScalar: TypeAlias = str | int | float | bool | None
JsonValue: TypeAlias = JsonScalar | list["JsonValue"] | dict[str, "JsonValue"]
JsonObject: TypeAlias = dict[str, JsonValue]


STRATEGY_LIBRARY_LIMIT: Final = 20
STRATEGY_TECHNIQUE_LIBRARY_LIMIT: Final = 1


def build_strategy_library(feature_hints: JsonObject, *, limit: int = STRATEGY_LIBRARY_LIMIT) -> list[JsonObject]:
    _ = feature_hints
    return _canonical_entries()[:limit]


def build_strategy_specialist_briefs(feature_hints: JsonObject) -> list[JsonObject]:
    briefs: list[JsonObject] = []
    raw_entries = _unique_entries(_raw_entries(feature_hints))
    for technique in CANONICAL_STRATEGY_TECHNIQUES:
        family = _find_family(technique.family)
        technique_entry = _technique_entry(technique)
        extra_entries = [entry for entry in raw_entries if _family_for(entry) == technique.family]
        required_refs = _merge_refs(technique.data_refs, [technique_entry, *extra_entries])
        briefs.append(
            {
                "family": technique.family,
                "technique_id": technique.category,
                "agent": strategy_specialist_agent_name(technique.category),
                "label": technique.name,
                "strategy_names": [technique.name],
                "focus": _brief_focus(technique),
                "document_focus": list(technique.document_focus),
                "checklist": _checklist_entries(technique.checklist),
                "hard_blockers": list(technique.hard_blockers),
                "source_doc": technique.source_doc,
                "session_window": family.session_window,
                "required_data_refs": required_refs[:12],
                "routing_reason": "문서 기준 매매기법 1개를 전담 점검한다.",
            }
        )
    return briefs


def strategy_specialist_agent_name(strategy_id: str) -> str:
    return f"strategy_{strategy_id}_analyst"


def build_strategy_library_for_technique(
    feature_hints: JsonObject,
    technique_id: str,
    *,
    limit: int = STRATEGY_TECHNIQUE_LIBRARY_LIMIT,
) -> list[JsonObject]:
    technique = _find_technique(technique_id)
    raw_entries = [entry for entry in _raw_entries(feature_hints) if _family_for(entry) == technique.family]
    entry = _technique_entry(technique)
    entry["data_refs"] = _merge_refs(technique.data_refs, raw_entries)
    return [entry][:limit]


def canonical_strategy_names() -> list[str]:
    return [technique.name for technique in CANONICAL_STRATEGY_TECHNIQUES]


def _find_family(family_id: str) -> StrategySpecialistFamily:
    for family in SPECIALIST_FAMILIES:
        if family.family == family_id:
            return family
    raise KeyError(f"unknown strategy specialist family: {family_id}")


def _find_technique(technique_id: str) -> StrategyTechnique:
    for technique in CANONICAL_STRATEGY_TECHNIQUES:
        if technique.category == technique_id:
            return technique
    raise KeyError(f"unknown strategy technique: {technique_id}")


def _canonical_entries() -> list[JsonObject]:
    return [_technique_entry(technique) for technique in CANONICAL_STRATEGY_TECHNIQUES]


def _technique_entry(technique: StrategyTechnique) -> JsonObject:
    return {
        "name": technique.name,
        "category": technique.category,
        "family": technique.family,
        "entry_template": technique.entry_template,
        "exit_template": technique.exit_template,
        "data_refs": list(technique.data_refs),
        "document_focus": list(technique.document_focus),
        "checklist": _checklist_entries(technique.checklist),
        "hard_blockers": list(technique.hard_blockers),
        "source_doc": technique.source_doc,
    }


def _brief_focus(technique: StrategyTechnique) -> str:
    notes = " ".join(technique.document_focus)
    checklist = " ".join(f"{item.axis}: {item.item}" for item in technique.checklist)
    blockers = "; ".join(technique.hard_blockers)
    return (
        f"{technique.name}: {technique.entry_template}. 문서 핵심: {notes}. "
        f"document-derived checklist: {checklist}. hard blockers: {blockers}. "
        f"실패/회피 기준: {technique.exit_template}."
    )


def _checklist_entries(items: tuple[ChecklistItem, ...]) -> list[JsonObject]:
    return [{"axis": item.axis, "item": item.item, "data_refs": list(item.data_refs)} for item in items]


def _raw_entries(feature_hints: JsonObject) -> list[JsonObject]:
    entries: list[JsonObject] = []
    for key in ("strategy_checklists", "short_term_checklists"):
        value = feature_hints.get(key)
        match value:
            case list():
                for item in value:
                    match item:
                        case dict():
                            clean = _clean_entry(item)
                            if clean is not None:
                                entries.append(clean)
            case _:
                continue
    return entries


def _clean_entry(item: JsonObject) -> JsonObject | None:
    name = _text(item, "name")
    if not name:
        return None
    return {
        "name": name,
        "category": _text(item, "category"),
        "entry_template": _text(item, "entry_template"),
        "exit_template": _text(item, "exit_template"),
        "data_refs": _string_list(item.get("data_refs")),
    }


def _unique_entries(entries: list[JsonObject]) -> list[JsonObject]:
    unique: list[JsonObject] = []
    seen: set[str] = set()
    for entry in entries:
        name = _text(entry, "name")
        if name and name not in seen:
            unique.append(entry)
            seen.add(name)
    return unique


def _family_for(entry: JsonObject) -> str:
    text = " ".join(
        _text(entry, key)
        for key in ("name", "category", "entry_template", "exit_template")
    ).lower()
    for family in SPECIALIST_FAMILIES:
        if any(keyword.lower() in text for keyword in family.keywords):
            return family.family
    return "general"


def _merge_refs(initial_refs: tuple[str, ...], entries: list[JsonObject]) -> list[str]:
    refs: list[str] = []
    for ref in initial_refs:
        _append_unique(refs, ref)
    for entry in entries:
        for ref in _string_list(entry.get("data_refs")):
            _append_unique(refs, ref)
    return refs


def _append_unique(items: list[str], value: str) -> None:
    if value and value not in items:
        items.append(value)


def _text(item: JsonObject, key: str) -> str:
    value = item.get(key)
    match value:
        case str():
            return value.strip()
        case int() | float() | bool():
            return str(value)
        case _:
            return ""


def _string_list(value: JsonValue | None) -> list[str]:
    match value:
        case list():
            return [item.strip() for item in value if isinstance(item, str) and item.strip()]
        case str():
            text = value.strip()
            return [text] if text else []
        case _:
            return []
