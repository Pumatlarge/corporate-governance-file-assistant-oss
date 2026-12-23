from __future__ import annotations

from typing import Any

from .meeting_bundle import materialize_all_meetings, meeting_type_label


def _validate_single_meeting(payload: dict[str, Any]) -> dict[str, Any]:
    errors: list[str] = []
    warnings: list[str] = []
    proposals = payload.get("proposals") or []
    attendance = payload.get("attendance") or []
    meeting_type = payload.get("meeting_type", "board")
    special_meetings = {
        "audit_committee": "审计委员会",
        "strategy_committee": "战略委员会",
        "nomination_committee": "提名委员会",
        "remuneration_committee": "薪酬与考核委员会",
        "independent_director_meeting": "独立董事专门会议",
    }
    participant_label = "独立董事" if meeting_type == "independent_director_meeting" else ("委员" if meeting_type in special_meetings else "董事")
    if not proposals:
        errors.append("至少需要填写一项议案。")
    if not payload.get("board_term"):
        errors.append("董事会届次不能为空。")
    if not payload.get("meeting_number"):
        errors.append("会议次数不能为空。")
    if payload.get("mode") != "书面传签方式" and not payload.get("venue"):
        errors.append("非书面传签会议必须填写会议地点。")
    active_participants = [
        item for item in attendance if item.get("status", "onsite") != "absent"
    ]
    participant_ids = {item.get("person_id") for item in active_participants}
    actual_count = len(active_participants)
    if not attendance:
        if meeting_type in special_meetings:
            errors.append(f"尚未设置{special_meetings[meeting_type]}成员，请先在公司人员名册中配置。")
        else:
            warnings.append("尚未设置董事出席状态。")

    def validate_vote(item: dict[str, Any], label: str) -> None:
        vote = item.get("vote") or {}
        total = sum(int(vote.get(key, 0)) for key in ("agree", "oppose", "abstain", "recuse"))
        if total != actual_count:
            errors.append(
                f"{label}表决票数合计为 {total}，与实际参与表决人数 {actual_count} 不一致。"
            )
        recused_ids = set(item.get("recused_person_ids") or [])
        director_votes = item.get("director_votes") or {}
        if director_votes:
            normalized_votes = {str(key): str(value) for key, value in director_votes.items()}
            valid_choices = {"agree", "oppose", "abstain", "recuse"}
            invalid_choices = set(normalized_votes.values()) - valid_choices
            if invalid_choices:
                errors.append(f"{label}包含无效的逐人表决选择。")
            voted_ids = {
                int(person_id)
                for person_id in normalized_votes
                if str(person_id).isdigit()
            }
            if voted_ids != participant_ids:
                errors.append(f"{label}逐人表决名单与实际参与表决{participant_label}不一致。")
            counted = {
                choice: sum(1 for value in normalized_votes.values() if value == choice)
                for choice in valid_choices
            }
            if any(int(vote.get(choice, 0)) != counted[choice] for choice in valid_choices):
                errors.append(f"{label}逐人表决选择与汇总票数不一致。")
            choice_recused_ids = {
                int(person_id)
                for person_id, choice in normalized_votes.items()
                if str(person_id).isdigit() and choice == "recuse"
            }
            if choice_recused_ids != recused_ids:
                errors.append(f"{label}逐人回避选择与回避人员名单不一致。")
        if int(vote.get("recuse", 0)) != len(recused_ids):
            errors.append(f"{label}回避票数与勾选的回避人员数量不一致。")
        if not recused_ids.issubset(participant_ids):
            errors.append(f"{label}包含未实际参与会议的回避人员。")

    for index, proposal in enumerate(proposals, start=1):
        label = f"议案{index}《{proposal.get('title', '')}》"
        if not str(proposal.get("title") or "").strip():
            errors.append(f"议案{index}名称不能为空。")
        children = proposal.get("children") or []
        if children:
            for child_index, child in enumerate(children, start=1):
                child_number = f"{index}.{child_index:02d}"
                child_label = f"子议案{child_number}《{child.get('title', '')}》"
                if not str(child.get("title") or "").strip():
                    errors.append(f"子议案{child_number}名称不能为空。")
                validate_vote(child, child_label)
        else:
            validate_vote(proposal, label)
        if not proposal.get("body_json"):
            warnings.append(f"{label}尚未填写正文。")
    return {
        "valid": not errors,
        "errors": errors,
        "warnings": warnings,
        "expected_count": len(attendance),
        "actual_count": actual_count,
    }


def validate_meeting(payload: dict[str, Any]) -> dict[str, Any]:
    meetings = materialize_all_meetings(payload)
    results = [_validate_single_meeting(meeting) for meeting in meetings]
    if len(results) == 1:
        return results[0]

    errors: list[str] = []
    warnings: list[str] = []
    sessions: dict[str, dict[str, Any]] = {}
    for meeting, result in zip(meetings, results, strict=True):
        meeting_type = str(meeting.get("meeting_type", "board"))
        label = str(meeting.get("meeting_label") or meeting_type_label(payload, meeting_type))
        sessions[meeting_type] = result
        errors.extend(f"【{label}】{message}" for message in result["errors"])
        warnings.extend(f"【{label}】{message}" for message in result["warnings"])
    return {
        "valid": not errors,
        "errors": errors,
        "warnings": warnings,
        "expected_count": sum(result["expected_count"] for result in results),
        "actual_count": sum(result["actual_count"] for result in results),
        "sessions": sessions,
    }
