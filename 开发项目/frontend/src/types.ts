export type PersonCategory = 'director' | 'supervisor' | 'executive' | 'secretary'
export type AttendanceStatus = 'onsite' | 'remote' | 'proxy' | 'absent'
export type VoteChoice = 'agree' | 'oppose' | 'abstain' | 'recuse'
export type MeetingType =
  | 'board'
  | 'audit_committee'
  | 'strategy_committee'
  | 'nomination_committee'
  | 'remuneration_committee'
  | 'independent_director_meeting'

export interface Company {
  id?: number
  full_name: string
  short_name: string
  stock_code: string
  exchange: string
  board_term: string
  default_venue: string
  default_mode: string
  contact_name: string
  contact_phone: string
  notice_delivery_method: string
  charter_name: string
  committees: string[]
  people?: Person[]
}

export interface Person {
  id?: number
  company_id?: number
  name: string
  salutation: string
  roles: string[]
  categories: PersonCategory[]
  active: boolean
  sort_order: number
  is_chairperson: boolean
  is_board_secretary: boolean
  committee_memberships: string[]
  committee_chairs: string[]
  director_kind?: 'independent' | 'non_independent' | ''
  committee_source_url?: string
  committee_source_title?: string
  committee_source_date?: string
  source_url: string
  source_date: string
  source_kind: string
  confidence: string
}

export interface Attendance {
  person_id: number
  person_name: string
  status: AttendanceStatus
  proxy_person_id: number | null
  proxy_person_name: string
}

export interface Vote {
  agree: number
  oppose: number
  abstain: number
  recuse: number
}

export interface MeetingVoteState {
  vote: Vote
  director_votes?: Record<string, VoteChoice>
  recused_person_ids: number[]
  recused_person_names: string[]
  decision_result: string
}

export interface ProposalReview {
  body_name: string
  meeting_type?: MeetingType
  meeting_term: string
  meeting_number: string
  result: string
  custom_text: string
}

export interface SubProposal {
  order: number
  title: string
  vote: Vote
  director_votes?: Record<string, VoteChoice>
  recused_person_ids: number[]
  recused_person_names: string[]
  decision_result: string
  meeting_votes?: Partial<Record<MeetingType, MeetingVoteState>>
}

export interface Proposal {
  order: number
  title: string
  body_json: Record<string, unknown>
  vote: Vote
  director_votes?: Record<string, VoteChoice>
  recused_person_ids: number[]
  recused_person_names: string[]
  submit_to_shareholders: boolean
  submit_to_board: boolean
  reviews: ProposalReview[]
  decision_result: string
  children: SubProposal[]
  meeting_votes?: Partial<Record<MeetingType, MeetingVoteState>>
}

export interface Meeting {
  id?: number
  status?: string
  company_id: number
  company_snapshot: Company
  people_snapshot: Person[]
  meeting_type: MeetingType
  meeting_types?: MeetingType[]
  board_term: string
  meeting_number: string
  meeting_numbers?: Partial<Record<MeetingType, string>>
  meeting_labels?: Partial<Record<MeetingType, string>>
  committee_labels?: Partial<Record<MeetingType, string>>
  held_at: string
  notice_at: string
  venue: string
  mode: string
  convener_name: string
  host_name: string
  convener_names?: Partial<Record<MeetingType, string>>
  host_names?: Partial<Record<MeetingType, string>>
  recorder_name: string
  contact_name: string
  contact_phone: string
  notice_delivery_method: string
  custom_note: string
  attendance: Attendance[]
  attendance_by_type?: Partial<Record<MeetingType, Attendance[]>>
  proposals: Proposal[]
  proposals_by_type?: Partial<Record<MeetingType, Proposal[]>>
  include_host_script: boolean
  created_at?: string
  updated_at?: string
}

export interface GenerationJob {
  id: number
  meeting_id: number
  status: 'queued' | 'running' | 'completed' | 'failed'
  result?: {
    zip_path: string
    output_dir: string
    version: string
    files: string[]
    manifest?: {
      word_qa_warning?: string
    }
    packages?: Array<{ meeting_type: MeetingType; label: string; folder: string; files: string[] }>
  }
  error?: string
  progress?: {
    stage: 'queued' | 'generating_documents' | 'word_qa' | 'completed' | 'failed'
    message: string
  }
  created_at: string
}

export interface AISettings {
  provider_name: string
  base_url: string
  model: string
  temperature: number
  timeout_seconds: number
  has_api_key: boolean
  api_key_masked: string
  consent_required?: boolean
}

export interface HostAttachment {
  id: number
  meeting_id: number
  filename: string
  content_type: string
  kind: 'docx' | 'pdf' | 'txt'
  byte_size: number
  extracted_text: string
  proposal_key: string
  created_at: string
}

export interface HostDraft {
  id: number
  meeting_id: number
  proposal_key: string
  version: number
  parent_id?: number | null
  selected: boolean
  title: string
  summary: string
  host_text: string
  uncertainties: string[]
  source_chunk_ids: string[]
  source_text?: string
  created_at: string
}

export interface HostJob {
  id: number
  meeting_id: number
  status: 'queued' | 'running' | 'completed' | 'failed'
  items: Array<{ proposal_key: string; status: 'completed' | 'failed'; draft_id?: number; error?: string }>
  error?: string
}

export interface ShareholderVote {
  agree: number
  agree_ratio: number
  oppose: number
  oppose_ratio: number
  abstain: number
  abstain_ratio: number
}

export interface ShareholderProposal {
  number: string
  title: string
  kind: 'ordinary' | 'cumulative'
  result: string
  vote: Partial<ShareholderVote>
  minority_vote: Partial<ShareholderVote>
  eligible_shares?: number
  elected_votes?: number
  elected_ratio?: number
  special_resolution: boolean
  recusal_required: boolean
  recusal_names: string[]
  recusal_entities: string[]
  discussion: string
}

export interface ShareholderMeetingData {
  company_full_name: string
  company_short_name: string
  stock_code: string
  meeting_name: string
  meeting_date: string
  meeting_time: string
  venue: string
  mode: string
  convener: string
  host: string
  recorder: string
  board_secretary: string
  directors: string[]
  executives: string[]
  law_firm: string
  lawyers: string[]
  legal_opinion: string
  has_rejected_proposals: boolean | null
  attendance: {
    shareholder_count: number
    represented_shares: number
    total_share_ratio: number
    voting_share_ratio: number
    total_shares: number
    non_voting_shares: number
    voting_shares: number
  }
  proposals: ShareholderProposal[]
  listen_items: string[]
  shareholder_questions: string
  counter_names: string[]
  supervisor_names: string[]
  source_placeholders?: string[]
}

export interface ShareholderMeeting {
  id?: number
  company_id: number
  status?: string
  title: string
  source_exchange: 'sse' | 'szse' | 'bse' | 'unknown'
  parser_version: string
  source_snapshot: {
    kind?: string
    warnings?: Array<{ id: string; severity: string; message: string }>
    preview_text?: string
    source_sha256?: string
  }
  data: ShareholderMeetingData
  overrides: Array<Record<string, unknown>>
  acknowledged_warnings: string[]
  change_reason: string
  latest_result?: {
    version: string
    files: Record<'resolution' | 'minutes' | 'zip', string>
  }
  created_at?: string
  updated_at?: string
}

export interface ShareholderVersion {
  id: number
  shareholder_meeting_id: number
  version: number
  reason: string
  created_at: string
}

export interface ShareholderGenerationJob {
  id: number
  shareholder_meeting_id: number
  status: 'queued' | 'running' | 'completed' | 'failed'
  result?: ShareholderMeeting['latest_result']
  error?: string
  progress?: { stage: string; message: string }
}
