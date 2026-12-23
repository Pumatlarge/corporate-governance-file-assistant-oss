from __future__ import annotations

from datetime import date, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


class PersonCategory(StrEnum):
    DIRECTOR = "director"
    SUPERVISOR = "supervisor"
    EXECUTIVE = "executive"
    SECRETARY = "secretary"


class AttendanceStatus(StrEnum):
    ONSITE = "onsite"
    REMOTE = "remote"
    PROXY = "proxy"
    ABSENT = "absent"


class VoteChoice(StrEnum):
    AGREE = "agree"
    OPPOSE = "oppose"
    ABSTAIN = "abstain"
    RECUSE = "recuse"


class MeetingType(StrEnum):
    BOARD = "board"
    AUDIT_COMMITTEE = "audit_committee"
    STRATEGY_COMMITTEE = "strategy_committee"
    NOMINATION_COMMITTEE = "nomination_committee"
    REMUNERATION_COMMITTEE = "remuneration_committee"
    INDEPENDENT_DIRECTOR_MEETING = "independent_director_meeting"


class CompanyInput(BaseModel):
    full_name: str = Field(min_length=1)
    short_name: str = ""
    stock_code: str = ""
    exchange: str = ""
    board_term: str = "第一届"
    default_venue: str = ""
    default_mode: str = "现场结合通讯方式"
    contact_name: str = ""
    contact_phone: str = ""
    notice_delivery_method: str = "电子邮件"
    charter_name: str = ""
    committees: list[str] = Field(
        default_factory=lambda: ["审计委员会", "提名委员会", "薪酬与考核委员会", "战略委员会"]
    )


class PersonInput(BaseModel):
    id: int | None = None
    company_id: int | None = None
    name: str = Field(min_length=1)
    salutation: str = ""
    roles: list[str] = Field(default_factory=list)
    categories: list[PersonCategory] = Field(default_factory=list)
    active: bool = True
    sort_order: int = 0
    is_chairperson: bool = False
    is_board_secretary: bool = False
    committee_memberships: list[str] = Field(default_factory=list)
    committee_chairs: list[str] = Field(default_factory=list)
    director_kind: str = ""
    committee_source_url: str = ""
    committee_source_title: str = ""
    committee_source_date: str = ""
    source_url: str = ""
    source_date: str = ""
    source_kind: str = "manual"
    confidence: str = "confirmed"


class PersonnelOrderInput(BaseModel):
    person_ids: list[int] = Field(min_length=1)


class AttendanceInput(BaseModel):
    person_id: int
    person_name: str
    status: AttendanceStatus = AttendanceStatus.ONSITE
    proxy_person_id: int | None = None
    proxy_person_name: str = ""


class ProposalReviewInput(BaseModel):
    body_name: str = ""
    meeting_type: MeetingType | None = None
    meeting_term: str = "第一届"
    meeting_number: str = "第一次"
    result: str = "审议通过"
    custom_text: str = ""


class VoteInput(BaseModel):
    agree: int = Field(ge=0, default=0)
    oppose: int = Field(ge=0, default=0)
    abstain: int = Field(ge=0, default=0)
    recuse: int = Field(ge=0, default=0)


class MeetingVoteInput(BaseModel):
    vote: VoteInput = Field(default_factory=VoteInput)
    director_votes: dict[str, VoteChoice] = Field(default_factory=dict)
    recused_person_ids: list[int] = Field(default_factory=list)
    recused_person_names: list[str] = Field(default_factory=list)
    decision_result: str = "通过"


class SubProposalInput(BaseModel):
    order: int = Field(ge=1)
    title: str = ""
    vote: VoteInput = Field(default_factory=VoteInput)
    director_votes: dict[str, VoteChoice] = Field(default_factory=dict)
    recused_person_ids: list[int] = Field(default_factory=list)
    recused_person_names: list[str] = Field(default_factory=list)
    decision_result: str = "通过"
    meeting_votes: dict[MeetingType, MeetingVoteInput] = Field(default_factory=dict)


class ProposalInput(BaseModel):
    order: int = Field(ge=1)
    # Drafts may be incomplete; required-field checks belong to validate_meeting().
    title: str = ""
    body_json: dict[str, Any] = Field(
        default_factory=lambda: {"type": "doc", "content": [{"type": "paragraph"}]}
    )
    vote: VoteInput = Field(default_factory=VoteInput)
    director_votes: dict[str, VoteChoice] = Field(default_factory=dict)
    recused_person_ids: list[int] = Field(default_factory=list)
    recused_person_names: list[str] = Field(default_factory=list)
    submit_to_shareholders: bool = False
    submit_to_board: bool = False
    reviews: list[ProposalReviewInput] = Field(default_factory=list)
    decision_result: str = "通过"
    children: list[SubProposalInput] = Field(default_factory=list)
    meeting_votes: dict[MeetingType, MeetingVoteInput] = Field(default_factory=dict)


class MeetingInput(BaseModel):
    company_id: int
    company_snapshot: CompanyInput
    people_snapshot: list[PersonInput] = Field(default_factory=list)
    meeting_type: MeetingType = MeetingType.BOARD
    meeting_types: list[MeetingType] = Field(default_factory=list)
    # Meeting drafts are intentionally saveable before all required fields exist.
    board_term: str = "第一届"
    meeting_number: str = "第一次"
    meeting_numbers: dict[MeetingType, str] = Field(default_factory=dict)
    meeting_labels: dict[MeetingType, str] = Field(default_factory=dict)
    committee_labels: dict[MeetingType, str] = Field(default_factory=dict)
    held_at: datetime
    notice_at: date | datetime
    venue: str = ""
    mode: str = "现场结合通讯方式"
    convener_name: str = ""
    host_name: str = ""
    convener_names: dict[MeetingType, str] = Field(default_factory=dict)
    host_names: dict[MeetingType, str] = Field(default_factory=dict)
    recorder_name: str = ""
    contact_name: str = ""
    contact_phone: str = ""
    notice_delivery_method: str = "电子邮件"
    custom_note: str = ""
    attendance: list[AttendanceInput] = Field(default_factory=list)
    attendance_by_type: dict[MeetingType, list[AttendanceInput]] = Field(default_factory=dict)
    proposals: list[ProposalInput] = Field(default_factory=list)
    proposals_by_type: dict[MeetingType, list[ProposalInput]] = Field(default_factory=dict)
    include_host_script: bool = False

class PersonnelPreviewRequest(BaseModel):
    stock_code: str = Field(pattern=r"^\d{6}$")
    exchange: str = ""


class PersonnelConfirmRequest(BaseModel):
    company_updates: dict[str, Any] = Field(default_factory=dict)
    people: list[PersonInput]
    sources: list[dict[str, Any]] = Field(default_factory=list)


class BackupRequest(BaseModel):
    target_path: str


class OutputDirectoryRequest(BaseModel):
    path: str


class AISettingsInput(BaseModel):
    provider_name: str = "OpenAI compatible"
    base_url: str
    api_key: str = ""
    clear_api_key: bool = False
    model: str
    temperature: float = 0.2
    timeout_seconds: int = 120


class HostGenerateItem(BaseModel):
    proposal_key: str
    title: str = ""
    source_type: str = "proposal"
    attachment_id: int | None = None
    preview_text: str = ""
    instruction: str = ""
    target_length: str = "标准"


class HostGenerateRequest(BaseModel):
    global_instruction: str = ""
    consent: bool = False
    items: list[HostGenerateItem] = Field(min_length=1, max_length=20)


class HostReviseRequest(BaseModel):
    instruction: str = Field(min_length=1)


class HostDraftEditRequest(BaseModel):
    summary: str = ""
    host_text: str = Field(min_length=1)
    uncertainties: list[str] = Field(default_factory=list)
    source_chunk_ids: list[str] = Field(default_factory=list)


class ShareholderMeetingInput(BaseModel):
    company_id: int
    title: str = ""
    source_exchange: str = "unknown"
    parser_version: str = "2"
    source_snapshot: dict[str, Any] = Field(default_factory=dict)
    data: dict[str, Any] = Field(default_factory=dict)
    overrides: list[dict[str, Any]] = Field(default_factory=list)
    acknowledged_warnings: list[str] = Field(default_factory=list)
    change_reason: str = "用户核对修正"


class ShareholderRestoreRequest(BaseModel):
    reason: str = "恢复历史版本"
