from __future__ import annotations

import copy
from typing import Any


MEETING_TYPE_LABELS = {
    "board": "董事会",
    "audit_committee": "董事会审计委员会",
    "strategy_committee": "董事会战略委员会",
    "nomination_committee": "董事会提名委员会",
    "remuneration_committee": "董事会薪酬与考核委员会",
    "independent_director_meeting": "独立董事专门会议",
}

COMMITTEE_TYPE_LABELS = {
    "audit_committee": "审计委员会",
    "strategy_committee": "战略委员会",
    "nomination_committee": "提名委员会",
    "remuneration_committee": "薪酬与考核委员会",
    "independent_director_meeting": "独立董事专门会议",
}


def meeting_type_label(meeting: dict[str, Any], meeting_type: str) -> str:
    custom = str((meeting.get("meeting_labels") or {}).get(meeting_type) or "").strip()
    return custom or MEETING_TYPE_LABELS.get(meeting_type, meeting_type)


def committee_type_label(meeting: dict[str, Any], meeting_type: str) -> str:
    custom = str((meeting.get("committee_labels") or {}).get(meeting_type) or "").strip()
    return custom or COMMITTEE_TYPE_LABELS.get(meeting_type, "")

VOTE_FIELDS = (
    "vote",
    "director_votes",
    "recused_person_ids",
    "recused_person_names",
    "decision_result",
)


def selected_meeting_types(meeting: dict[str, Any]) -> list[str]:
    raw = meeting.get("meeting_types") or [meeting.get("meeting_type", "board")]
    result: list[str] = []
    for value in raw:
        normalized = str(value)
        if normalized in MEETING_TYPE_LABELS and normalized not in result:
            result.append(normalized)
    return result or ["board"]


def _overlay_vote(item: dict[str, Any], meeting_type: str) -> None:
    state = (item.get("meeting_votes") or {}).get(meeting_type) or {}
    for field in VOTE_FIELDS:
        if field in state:
            item[field] = copy.deepcopy(state[field])
    item.pop("meeting_votes", None)


def materialize_meeting(meeting: dict[str, Any], meeting_type: str) -> dict[str, Any]:
    """Build one ordinary meeting payload from a combined-meeting draft."""
    result = copy.deepcopy(meeting)
    result["meeting_type"] = meeting_type
    result["meeting_types"] = [meeting_type]
    field_maps = {
        "meeting_number": "meeting_numbers",
        "convener_name": "convener_names",
        "host_name": "host_names",
        "attendance": "attendance_by_type",
        "meeting_label": "meeting_labels",
        "committee_label": "committee_labels",
    }
    for field, map_name in field_maps.items():
        values = result.get(map_name) or {}
        if meeting_type in values:
            result[field] = copy.deepcopy(values[meeting_type])
        result.pop(map_name, None)
    proposals_by_type = result.pop("proposals_by_type", None)
    if proposals_by_type:
        result["proposals"] = copy.deepcopy(proposals_by_type.get(meeting_type) or [])
    for proposal in result.get("proposals") or []:
        _overlay_vote(proposal, meeting_type)
        for child in proposal.get("children") or []:
            _overlay_vote(child, meeting_type)
    return result


def materialize_all_meetings(meeting: dict[str, Any]) -> list[dict[str, Any]]:
    return [materialize_meeting(meeting, meeting_type) for meeting_type in selected_meeting_types(meeting)]
