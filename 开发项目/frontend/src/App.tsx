import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  AlertCircle,
  ArrowRight,
  Building2,
  Bot,
  CalendarDays,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  ChevronDown,
  ChevronUp,
  Circle,
  CircleHelp,
  ClipboardList,
  Download,
  FileArchive,
  FileText,
  FolderOpen,
  GripVertical,
  Home,
  LoaderCircle,
  Plus,
  RefreshCw,
  Save,
  Send,
  Search,
  Settings,
  Landmark,
  Trash2,
  Upload,
  Users,
} from 'lucide-react'
import { api, initializeSession, mutation } from './api'
import appIcon from './assets/app-icon-geometry.png'
import type {
  Company,
  AISettings,
  GenerationJob,
  HostAttachment,
  HostDraft,
  HostJob,
  Meeting,
  MeetingVoteState,
  MeetingType,
  Person,
  PersonCategory,
  Proposal,
  ProposalReview,
  SubProposal,
  ShareholderGenerationJob,
  ShareholderMeeting,
  ShareholderProposal,
  ShareholderVersion,
  VoteChoice,
} from './types'

type View = 'home' | 'companies' | 'meeting' | 'hostAssistant' | 'shareholders' | 'history' | 'settings'

const blankCompany = (): Company => ({
  full_name: '',
  short_name: '',
  stock_code: '',
  exchange: '',
  board_term: '第一届',
  default_venue: '',
  default_mode: '现场结合通讯方式',
  contact_name: '',
  contact_phone: '',
  notice_delivery_method: '电子邮件',
  charter_name: '',
  committees: ['审计委员会', '提名委员会', '薪酬与考核委员会', '战略委员会'],
})

const blankPerson = (): Person => ({
  name: '',
  salutation: '',
  roles: [],
  categories: ['director'],
  active: true,
  sort_order: 0,
  is_chairperson: false,
  is_board_secretary: false,
  committee_memberships: [],
  committee_chairs: [],
  director_kind: 'non_independent',
  committee_source_url: '',
  committee_source_title: '',
  committee_source_date: '',
  source_url: '',
  source_date: '',
  source_kind: 'manual',
  confidence: 'confirmed',
})

const emptyDoc = { type: 'doc', content: [{ type: 'paragraph', content: [] }] }

function bodyJsonToPlainText(value: Record<string, any> | null | undefined): string {
  const lines: string[] = []
  const textOf = (node: Record<string, any>): string => {
    if (node.type === 'text') return node.text ?? ''
    return (node.content ?? []).map(textOf).join('')
  }
  const walk = (node: Record<string, any>) => {
    if (['paragraph', 'heading', 'listItem', 'tableRow'].includes(node.type)) {
      lines.push(textOf(node))
      return
    }
    for (const child of node.content ?? []) walk(child)
  }
  walk(value ?? emptyDoc)
  return lines.join('\n')
}

function plainTextToBodyJson(value: string) {
  return {
    type: 'doc',
    content: value.split(/\r?\n/).map((line) => ({
      type: 'paragraph',
      content: line ? [{ type: 'text', text: line }] : [],
    })),
  }
}

function chineseNumber(value: number): string {
  const digits = ['', '一', '二', '三', '四', '五', '六', '七', '八', '九']
  const hundreds = Math.floor(value / 100)
  const tens = Math.floor((value % 100) / 10)
  const ones = value % 10
  let result = hundreds ? `${digits[hundreds]}百` : ''
  if (hundreds && tens === 0 && ones) result += '零'
  if (tens) result += `${tens === 1 && !hundreds ? '' : digits[tens]}十`
  if (ones) result += digits[ones]
  return result
}

const BOARD_TERMS = Array.from({ length: 999 }, (_, index) => `第${chineseNumber(index + 1)}届`)
const MEETING_NUMBERS = Array.from({ length: 999 }, (_, index) => `第${chineseNumber(index + 1)}次`)
const MEETING_MODES = ['现场结合通讯方式', '书面传签方式', '现场方式', '通讯方式']
const REVIEW_BODIES = ['审计委员会', '提名委员会', '薪酬与考核委员会', '战略委员会']
const MEETING_TYPE_LABELS: Record<MeetingType, string> = {
  board: '董事会',
  audit_committee: '董事会审计委员会',
  strategy_committee: '董事会战略委员会',
  nomination_committee: '董事会提名委员会',
  remuneration_committee: '董事会薪酬与考核委员会',
  independent_director_meeting: '独立董事专门会议',
}
const SPECIAL_MEETING_MEMBERSHIP: Partial<Record<MeetingType, string>> = {
  audit_committee: '审计委员会',
  strategy_committee: '战略委员会',
  nomination_committee: '提名委员会',
  remuneration_committee: '薪酬与考核委员会',
  independent_director_meeting: '独立董事专门会议',
}
const COMMITTEE_CONFIGS = Object.entries(SPECIAL_MEETING_MEMBERSHIP) as [MeetingType, string][]
const VOTE_LABELS: Record<VoteChoice, string> = {
  agree: '同意',
  oppose: '反对',
  abstain: '弃权',
  recuse: '回避',
}

function selectedMeetingTypes(meeting: Pick<Meeting, 'meeting_type' | 'meeting_types'>): MeetingType[] {
  return meeting.meeting_types?.length ? meeting.meeting_types : [meeting.meeting_type ?? 'board']
}

function meetingTypeLabel(meeting: Pick<Meeting, 'meeting_labels'>, type: MeetingType): string {
  return meeting.meeting_labels?.[type]?.trim() || MEETING_TYPE_LABELS[type]
}

function committeeTypeLabel(meeting: Pick<Meeting, 'committee_labels'>, type: MeetingType): string {
  return meeting.committee_labels?.[type]?.trim() || SPECIAL_MEETING_MEMBERSHIP[type] || ''
}

function normalizedMeetingBodyName(value: string): string {
  let normalized = value.replace(/\s/g, '').replace(/^公司/, '')
  if (normalized.endsWith('会议')) normalized = normalized.slice(0, -2)
  if (normalized.startsWith('董事会') && normalized.length > 3) normalized = normalized.slice(3)
  return normalized
}

function repairMeetingPersonIds(meeting: Meeting, companies: Company[]): Meeting {
  const company = companies.find((item) => item.id === meeting.company_id)
  const currentPeople = company?.people ?? []
  const idByName = new Map(currentPeople.filter((person) => person.id).map((person) => [person.name, person.id!]))
  const people_snapshot = meeting.people_snapshot.map((person) => ({
    ...person,
    id: person.id ?? idByName.get(person.name),
  }))
  for (const person of people_snapshot) {
    if (person.id) idByName.set(person.name, person.id)
  }
  const repairAttendance = (items: Meeting['attendance'] = []) => items.map((item) => ({
    ...item,
    person_id: item.person_id ?? idByName.get(item.person_name),
  })).filter((item): item is Meeting['attendance'][number] => Number.isInteger(item.person_id))
  const attendance_by_type = Object.fromEntries(
    Object.entries(meeting.attendance_by_type ?? {}).map(([type, items]) => [type, repairAttendance(items)]),
  ) as Meeting['attendance_by_type']
  return {
    ...meeting,
    people_snapshot,
    attendance: repairAttendance(meeting.attendance),
    attendance_by_type,
  }
}

function attendanceFor(meeting: Meeting, type: MeetingType): Meeting['attendance'] {
  return meeting.attendance_by_type?.[type] ?? (type === meeting.meeting_type ? meeting.attendance : [])
}

function proposalsFor(meeting: Meeting, type: MeetingType): Proposal[] {
  if (meeting.proposals_by_type && Object.prototype.hasOwnProperty.call(meeting.proposals_by_type, type)) {
    return meeting.proposals_by_type[type] ?? []
  }
  return meeting.proposals ?? []
}

function withProposalsFor(meeting: Meeting, type: MeetingType, proposals: Proposal[]): Meeting {
  const ordered = proposals.map((proposal, index) => ({ ...proposal, order: index + 1 }))
  const proposals_by_type = { ...(meeting.proposals_by_type ?? {}), [type]: ordered }
  const primary = selectedMeetingTypes(meeting)[0]
  return {
    ...meeting,
    proposals_by_type,
    proposals: type === primary ? ordered : (proposals_by_type[primary] ?? meeting.proposals),
  }
}

function proposalCountSummary(meeting: Meeting): string {
  return selectedMeetingTypes(meeting)
    .map((type) => `${meetingTypeLabel(meeting, type)} ${proposalsFor(meeting, type).length} 项`)
    .join('；')
}

function meetingName(meeting: Pick<Meeting, 'meeting_type' | 'meeting_types' | 'board_term' | 'meeting_number' | 'meeting_numbers' | 'meeting_labels'>): string {
  const types = selectedMeetingTypes(meeting)
  if (types.length > 1) return `${types.map((type) => meetingTypeLabel(meeting, type)).join('＋')}组合会议`
  const type = types[0]
  return `${meeting.board_term}${meetingTypeLabel(meeting, type)}${meeting.meeting_numbers?.[type] ?? meeting.meeting_number}会议`
}

function meetingParticipantLabel(meetingType: MeetingType): string {
  if (meetingType === 'independent_director_meeting') return '独立董事'
  return meetingType === 'board' ? '董事' : '委员'
}

function directorKind(person: Pick<Person, 'director_kind' | 'roles'>): 'independent' | 'non_independent' {
  if (person.director_kind === 'independent') return 'independent'
  if (person.director_kind === 'non_independent') return 'non_independent'
  return person.roles.some((role) => role.includes('独立董事') && !role.includes('非独立董事'))
    ? 'independent'
    : 'non_independent'
}

function SelectOptions({ values, current }: { values: string[]; current?: string }) {
  const options = current && !values.includes(current) ? [current, ...values] : values
  return <>{options.map((value) => <option value={value} key={value}>{value}</option>)}</>
}

function localInput(offsetDays = 0): string {
  const date = new Date()
  date.setDate(date.getDate() + offsetDays)
  const shifted = new Date(date.getTime() - date.getTimezoneOffset() * 60_000)
  return shifted.toISOString().slice(0, 16)
}

function localDate(offsetDays = 0): string {
  return localInput(offsetDays).slice(0, 10)
}

function eligiblePeople(company: Company, meetingType: MeetingType): Person[] {
  const people = (company.people ?? []).filter((person) => person.active)
  const membership = SPECIAL_MEETING_MEMBERSHIP[meetingType]
  if (membership) {
    return people
      .filter((person) => (person.committee_memberships ?? []).includes(membership))
      .sort((a, b) => a.sort_order - b.sort_order)
  }
  return people
    .filter((person) => {
      const hasDirectorRole = person.roles.some((role) => role.includes('董事') && !role.includes('董事会秘书'))
      const secretaryOnly = person.is_board_secretary && !hasDirectorRole
      return person.categories.includes('director') && !secretaryOnly
    })
    .sort((a, b) => a.sort_order - b.sort_order)
}

function meetingForCompany(company: Company, meetingType: MeetingType = 'board'): Meeting {
  const people = (company.people ?? []).filter((person) => person.active)
  const voters = eligiblePeople(company, meetingType)
  const membership = SPECIAL_MEETING_MEMBERSHIP[meetingType]
  const chair = membership
    ? voters.find((person) => (person.committee_chairs ?? []).includes(membership)) ?? voters[0]
    : voters.find((person) => person.is_chairperson) ?? voters[0]
  const secretary = people.find((person) => person.is_board_secretary || person.categories.includes('secretary'))
  return {
    company_id: company.id!,
    company_snapshot: { ...company, people: undefined },
    people_snapshot: people,
    meeting_type: meetingType,
    meeting_types: [meetingType],
    board_term: company.board_term || BOARD_TERMS[0],
    meeting_number: MEETING_NUMBERS[0],
    meeting_numbers: { [meetingType]: MEETING_NUMBERS[0] },
    meeting_labels: {},
    committee_labels: {},
    held_at: localInput(4),
    notice_at: localDate(),
    venue: company.default_venue,
    mode: company.default_mode,
    convener_name: chair?.name ?? '',
    host_name: chair?.name ?? '',
    convener_names: { [meetingType]: chair?.name ?? '' },
    host_names: { [meetingType]: chair?.name ?? '' },
    recorder_name: secretary?.name ?? company.contact_name,
    contact_name: company.contact_name,
    contact_phone: company.contact_phone,
    notice_delivery_method: company.notice_delivery_method,
    custom_note: '',
    attendance: voters.map((person) => ({
      person_id: person.id!,
      person_name: person.name,
      status: 'onsite',
      proxy_person_id: null,
      proxy_person_name: '',
    })),
    attendance_by_type: {
      [meetingType]: voters.map((person) => ({
        person_id: person.id!, person_name: person.name, status: 'onsite', proxy_person_id: null, proxy_person_name: '',
      })),
    },
    proposals: [],
    proposals_by_type: { [meetingType]: [] },
    include_host_script: false,
  }
}

function newProposal(order: number, attendance: Meeting['attendance'], meetingType: MeetingType = 'board'): Proposal {
  const participants = attendance.filter((item) => item.status !== 'absent')
  return {
    order,
    title: '',
    body_json: emptyDoc,
    vote: { agree: participants.length, oppose: 0, abstain: 0, recuse: 0 },
    director_votes: Object.fromEntries(participants.map((item) => [String(item.person_id), 'agree'])),
    recused_person_ids: [],
    recused_person_names: [],
    submit_to_shareholders: false,
    submit_to_board: meetingType !== 'board',
    reviews: [],
    decision_result: '通过',
    children: [],
  }
}

function newSubProposal(order: number, attendance: Meeting['attendance']): SubProposal {
  const participants = attendance.filter((item) => item.status !== 'absent')
  return {
    order,
    title: '',
    vote: { agree: participants.length, oppose: 0, abstain: 0, recuse: 0 },
    director_votes: Object.fromEntries(participants.map((item) => [String(item.person_id), 'agree'])),
    recused_person_ids: [],
    recused_person_names: [],
    decision_result: '通过',
  }
}

function newProposalForMeeting(meeting: Meeting, type: MeetingType): Proposal {
  return newProposal(proposalsFor(meeting, type).length + 1, attendanceFor(meeting, type), type)
}

function newSubProposalForMeeting(meeting: Meeting, type: MeetingType, order: number): SubProposal {
  return newSubProposal(order, attendanceFor(meeting, type))
}

function itemForMeeting<T extends Votable & { meeting_votes?: Partial<Record<MeetingType, MeetingVoteState>> }>(item: T, type: MeetingType): T {
  return { ...item, ...(item.meeting_votes?.[type] ?? {}) }
}

type Votable = Pick<SubProposal, 'vote' | 'director_votes' | 'recused_person_ids' | 'recused_person_names' | 'decision_result'>

function normalizedDirectorVotes(proposal: Votable, attendance: Meeting['attendance']): Record<string, VoteChoice> {
  const participants = attendance.filter((item) => item.status !== 'absent')
  const participantIds = new Set(participants.map((item) => String(item.person_id)))
  const existing = proposal.director_votes ?? {}
  if (Object.keys(existing).length) {
    return Object.fromEntries(
      participants.map((item) => [
        String(item.person_id),
        participantIds.has(String(item.person_id)) ? (existing[String(item.person_id)] ?? 'agree') : 'agree',
      ]),
    )
  }
  const result: Record<string, VoteChoice> = {}
  const recused = new Set((proposal.recused_person_ids ?? []).map(String))
  participants.forEach((item) => {
    if (recused.has(String(item.person_id))) result[String(item.person_id)] = 'recuse'
  })
  const remaining = participants.filter((item) => !result[String(item.person_id)])
  const sequence: VoteChoice[] = [
    ...Array(proposal.vote?.agree ?? remaining.length).fill('agree'),
    ...Array(proposal.vote?.oppose ?? 0).fill('oppose'),
    ...Array(proposal.vote?.abstain ?? 0).fill('abstain'),
  ]
  remaining.forEach((item, index) => { result[String(item.person_id)] = sequence[index] ?? 'agree' })
  return result
}

function proposalWithDirectorVotes<T extends Votable>(proposal: T, attendance: Meeting['attendance']): T {
  const director_votes = normalizedDirectorVotes(proposal, attendance)
  const vote = { agree: 0, oppose: 0, abstain: 0, recuse: 0 }
  Object.values(director_votes).forEach((choice) => { vote[choice] += 1 })
  const recusedIds = Object.entries(director_votes)
    .filter(([, choice]) => choice === 'recuse')
    .map(([id]) => Number(id))
  return {
    ...proposal,
    director_votes,
    vote,
    recused_person_ids: recusedIds,
    recused_person_names: attendance.filter((item) => recusedIds.includes(item.person_id)).map((item) => item.person_name),
  }
}

function normalizeMeetingVotes(meeting: Meeting): Meeting {
  const types = selectedMeetingTypes(meeting)
  const hasIndependentLists = Boolean(meeting.proposals_by_type && Object.keys(meeting.proposals_by_type).length)
  const proposals_by_type: Partial<Record<MeetingType, Proposal[]>> = { ...(meeting.proposals_by_type ?? {}) }
  for (const type of types) {
    const attendance = attendanceFor(meeting, type)
    const source = hasIndependentLists ? (meeting.proposals_by_type?.[type] ?? []) : meeting.proposals
    proposals_by_type[type] = source.map((original, proposalIndex) => {
      const current = structuredClone(itemForMeeting(original, type))
      delete current.meeting_votes
      const children = (original.children ?? []).map((child, childIndex) => {
        const childCurrent = structuredClone(itemForMeeting(child, type))
        delete childCurrent.meeting_votes
        return proposalWithDirectorVotes({ ...childCurrent, order: childIndex + 1 }, attendance)
      })
      if (children.length) {
        return {
          ...current,
          order: proposalIndex + 1,
          vote: { agree: 0, oppose: 0, abstain: 0, recuse: 0 },
          director_votes: {},
          recused_person_ids: [],
          recused_person_names: [],
          children,
        }
      }
      return proposalWithDirectorVotes({ ...current, order: proposalIndex + 1, children: [] }, attendance)
    })
  }
  const primary = types[0]
  const proposals = proposals_by_type[primary] ?? []
  return {
    ...meeting,
    meeting_type: primary,
    meeting_types: types,
    meeting_number: meeting.meeting_numbers?.[primary] ?? meeting.meeting_number,
    convener_name: meeting.convener_names?.[primary] ?? meeting.convener_name,
    host_name: meeting.host_names?.[primary] ?? meeting.host_name,
    attendance: attendanceFor(meeting, primary),
    proposals,
    proposals_by_type,
  }
}

function copyProposalForMeeting(meeting: Meeting, source: Proposal, targetType: MeetingType): Proposal {
  const attendance = attendanceFor(meeting, targetType)
  const initial = newProposal(proposalsFor(meeting, targetType).length + 1, attendance, targetType)
  const targetNames = new Set([
    meetingTypeLabel(meeting, targetType),
    committeeTypeLabel(meeting, targetType),
  ].map(normalizedMeetingBodyName).filter(Boolean))
  const copied = structuredClone(source)
  delete copied.meeting_votes
  const children = (copied.children ?? []).map((child, index) => {
    const childInitial = newSubProposal(index + 1, attendance)
    delete child.meeting_votes
    return {
      ...child,
      ...childInitial,
      order: index + 1,
      title: child.title,
      decision_result: childInitial.decision_result,
    }
  })
  return {
    ...copied,
    order: initial.order,
    vote: children.length ? { agree: 0, oppose: 0, abstain: 0, recuse: 0 } : initial.vote,
    director_votes: children.length ? {} : initial.director_votes,
    recused_person_ids: [],
    recused_person_names: [],
    decision_result: initial.decision_result,
    submit_to_board: targetType !== 'board',
    reviews: copied.reviews.filter((review) => (
      review.meeting_type !== targetType
      && !targetNames.has(normalizedMeetingBodyName(review.body_name))
    )),
    children,
  }
}

function Field({
  label,
  children,
  wide = false,
  id,
  className = '',
}: {
  label: string
  children: React.ReactNode
  wide?: boolean
  id?: string
  className?: string
}) {
  return (
    <label id={id} className={`field${wide ? ' wide' : ''}${className ? ` ${className}` : ''}`}>
      <span>{label}</span>
      {children}
    </label>
  )
}

function StatusPill({ children, tone = 'neutral' }: { children: React.ReactNode; tone?: 'neutral' | 'good' | 'warn' | 'bad' }) {
  return <span className={`status-pill ${tone}`}>{children}</span>
}

function ConfirmDialog({
  title,
  children,
  confirmLabel = '仍然保存',
  cancelLabel = '返回填写',
  onConfirm,
  onCancel,
}: {
  title: string
  children: React.ReactNode
  confirmLabel?: string
  cancelLabel?: string
  onConfirm: () => void
  onCancel: () => void
}) {
  return (
    <div className="modal-backdrop" role="presentation" onMouseDown={onCancel}>
      <div className="theme-modal" role="dialog" aria-modal="true" aria-labelledby="confirm-dialog-title" onMouseDown={(event) => event.stopPropagation()}>
        <div className="modal-icon"><FileText size={22} /></div>
        <div className="modal-copy">
          <h3 id="confirm-dialog-title">{title}</h3>
          {children}
        </div>
        <div className="modal-actions">
          <button className="secondary" type="button" onClick={onCancel}>{cancelLabel}</button>
          <button className="primary" type="button" onClick={onConfirm}>{confirmLabel}</button>
        </div>
      </div>
    </div>
  )
}

function CompanyPanel({ companies, refresh }: { companies: Company[]; refresh: () => Promise<void> }) {
  const [draft, setDraft] = useState<Company>(blankCompany())
  const [selected, setSelected] = useState<Company | null>(null)
  const [companyMode, setCompanyMode] = useState<'existing' | 'create'>(companies.length ? 'existing' : 'create')
  const [personDraft, setPersonDraft] = useState<Person>(blankPerson())
  const [query, setQuery] = useState('')
  const [results, setResults] = useState<Array<Record<string, string>>>([])
  const [preview, setPreview] = useState<Record<string, any> | null>(null)
  const [busy, setBusy] = useState('')
  const [message, setMessage] = useState('')
  const [missingFields, setMissingFields] = useState<string[] | null>(null)
  const [deleteTarget, setDeleteTarget] = useState<Company | null>(null)
  const [draggedPersonId, setDraggedPersonId] = useState<number | null>(null)
  const [dragOverPersonId, setDragOverPersonId] = useState<number | null>(null)
  const [editingCommittee, setEditingCommittee] = useState<string | null>(null)

  const selectCompany = (company: Company) => {
    setCompanyMode('existing')
    setSelected(company)
    setDraft({ ...company })
    setPreview(null)
    setMessage('')
    setEditingCommittee(null)
  }

  const startCreatingCompany = () => {
    setCompanyMode('create')
    setSelected(null)
    setDraft(blankCompany())
    setPreview(null)
    setQuery('')
    setResults([])
    setMessage('')
    setMissingFields(null)
    setEditingCommittee(null)
  }

  useEffect(() => {
    if (companyMode !== 'existing') return
    if (companies.length === 0) {
      setCompanyMode('create')
      return
    }
    if (!selected?.id || !companies.some((company) => company.id === selected.id)) {
      selectCompany(companies[0])
    }
  }, [companies, companyMode, selected?.id])

  const persistCompany = async () => {
    setMissingFields(null)
    setBusy('save')
    setMessage('')
    try {
      const saved = draft.id
        ? await api<Company>(`/api/companies/${draft.id}`, mutation('PUT', draft))
        : await api<Company>('/api/companies', mutation('POST', draft))
      await refresh()
      let updated = saved
      if (saved.id) {
        try {
          updated = await api<Company>(`/api/companies/${saved.id}`)
        } catch {
          // The save itself has succeeded; retain the response if the refresh request fails.
        }
      }
      selectCompany(updated)
      setMessage('公司档案已保存。')
    } catch (error) {
      setMessage((error as Error).message)
    } finally {
      setBusy('')
    }
  }

  const save = async () => {
    const missing = [
      !draft.short_name.trim() && '公司简称',
      !draft.stock_code.trim() && '证券代码',
      !draft.exchange.trim() && '交易所',
      !draft.board_term.trim() && '董事会届次',
      draft.default_mode !== '书面传签方式' && !draft.default_venue.trim() && '默认会议地点',
      !draft.contact_name.trim() && '联系人／董事会秘书',
      !draft.contact_phone.trim() && 'IR 联系电话',
      !draft.charter_name.trim() && '公司章程名称',
    ].filter(Boolean) as string[]
    if (missing.length) {
      setMissingFields(missing)
      return
    }
    await persistCompany()
  }

  const runSearch = async () => {
    if (!query.trim()) return
    setBusy('search')
    setMessage('')
    try {
      setResults(await api(`/api/companies/search?q=${encodeURIComponent(query.trim())}`))
    } catch (error) {
      setMessage((error as Error).message)
    } finally {
      setBusy('')
    }
  }

  const useSearchResult = (row: Record<string, string>) => {
    setDraft({
      ...draft,
      stock_code: row.stock_code,
      short_name: row.short_name,
      full_name: row.full_name || '',
      exchange: row.exchange,
    })
    setMessage(
      row.full_name
        ? `已带入披露公司全称：${row.full_name}`
        : '未取得披露公司全称，请以公司公告中的完整名称补充，系统不会用证券简称拼接。',
    )
    setResults([])
  }

  const importPersonnel = async () => {
    if (!draft.id || !draft.stock_code) return
    setBusy('personnel')
    setMessage('')
    try {
      const result = await api<Record<string, any>>(
        `/api/companies/${draft.id}/personnel-preview`,
        mutation('POST', { stock_code: draft.stock_code, exchange: draft.exchange }),
      )
      setPreview(result)
    } catch (error) {
      setMessage((error as Error).message)
    } finally {
      setBusy('')
    }
  }

  const confirmPersonnel = async () => {
    if (!draft.id || !preview) return
    setBusy('confirm')
    try {
      const profile = preview.company_profile ?? {}
      const companyUpdates = {
        ...(preview.board_term ? { board_term: preview.board_term } : {}),
        ...(profile.contact_name ? { contact_name: profile.contact_name } : {}),
        ...(profile.contact_phone ? { contact_phone: profile.contact_phone } : {}),
        ...(profile.full_name ? { full_name: profile.full_name } : {}),
      }
      await api(`/api/companies/${draft.id}/personnel-confirm`, mutation('POST', {
        company_updates: companyUpdates,
        people: preview.people,
        sources: preview.sources,
      }))
      await refresh()
      const updated = await api<Company>(`/api/companies/${draft.id}`)
      selectCompany(updated)
      setMessage('人员快照已确认保存。')
    } catch (error) {
      setMessage((error as Error).message)
    } finally {
      setBusy('')
    }
  }

  const updatePreviewCommittee = (personIndex: number, committee: string, member: boolean, chair = false) => {
    if (!preview) return
    const people = (preview.people ?? []).map((person: Person, index: number) => {
      const memberships = new Set(person.committee_memberships ?? [])
      const chairs = new Set(person.committee_chairs ?? [])
      if (index === personIndex) {
        if (member || chair) memberships.add(committee)
        else memberships.delete(committee)
        if (chair) chairs.add(committee)
        if (!member && !chair) chairs.delete(committee)
      } else if (chair) {
        chairs.delete(committee)
      }
      return { ...person, committee_memberships: [...memberships], committee_chairs: [...chairs] }
    })
    setPreview({ ...preview, people })
  }

  const addPerson = async () => {
    if (!draft.id || !personDraft.name.trim()) return
    setBusy('addPerson')
    try {
      await api(`/api/companies/${draft.id}/people`, mutation('POST', {
        ...personDraft,
        roles: personDraft.roles.filter(Boolean),
        sort_order: (selected?.people?.length ?? 0) + 1,
      }))
      await refresh()
      const updated = await api<Company>(`/api/companies/${draft.id}`)
      selectCompany(updated)
      setPersonDraft(blankPerson())
    } catch (error) {
      setMessage((error as Error).message)
    } finally {
      setBusy('')
    }
  }

  const deletePerson = async (person: Person) => {
    if (!person.id || !draft.id) return
    await api(`/api/people/${person.id}`, mutation('DELETE'))
    await refresh()
    const updated = await api<Company>(`/api/companies/${draft.id}`)
    selectCompany(updated)
  }

  const updateCommittee = async (person: Person, committee: string, member: boolean, chair = false) => {
    if (!person.id || !draft.id || busy === 'committee') return
    setBusy('committee')
    setMessage('')
    try {
      const memberships = new Set(person.committee_memberships ?? [])
      const chairs = new Set(person.committee_chairs ?? [])
      if (member) memberships.add(committee)
      else {
        memberships.delete(committee)
        chairs.delete(committee)
      }
      if (chair) {
        memberships.add(committee)
        chairs.add(committee)
      }
      if (chair) {
        for (const other of orderedPeople) {
          if (!other.id || other.id === person.id || !(other.committee_chairs ?? []).includes(committee)) continue
          await api(`/api/people/${other.id}`, mutation('PUT', {
            ...other,
            committee_chairs: (other.committee_chairs ?? []).filter((name) => name !== committee),
          }))
        }
      }
      await api(`/api/people/${person.id}`, mutation('PUT', {
        ...person,
        director_kind: directorKind(person),
        committee_memberships: Array.from(memberships),
        committee_chairs: Array.from(chairs),
      }))
      await refresh()
      const updated = await api<Company>(`/api/companies/${draft.id}`)
      selectCompany(updated)
      setMessage(`${committee}成员配置已保存。`)
    } catch (error) {
      setMessage((error as Error).message)
    } finally {
      setBusy('')
    }
  }

  const orderedPeople = [...(selected?.people ?? [])].sort(
    (a, b) => a.sort_order - b.sort_order || (a.id ?? 0) - (b.id ?? 0),
  )

  const persistPeopleOrder = async (reordered: Person[]) => {
    if (!draft.id || busy === 'reorderPeople') return
    const normalized = reordered.map((item, position) => ({ ...item, sort_order: position + 1 }))
    const previous = orderedPeople
    setSelected((current) => current ? { ...current, people: normalized } : current)
    setDraft((current) => ({ ...current, people: normalized }))
    setBusy('reorderPeople')
    setMessage('')
    try {
      await api(`/api/companies/${draft.id}/people-order`, mutation('PUT', {
        person_ids: normalized.map((item) => item.id),
      }))
      await refresh()
      const updated = await api<Company>(`/api/companies/${draft.id}`)
      selectCompany(updated)
      setMessage('人员顺序已保存，后续生成的签到册和签字页将按此顺序排列。')
    } catch (error) {
      setSelected((current) => current ? { ...current, people: previous } : current)
      setDraft((current) => ({ ...current, people: previous }))
      setMessage((error as Error).message)
    } finally {
      setBusy('')
    }
  }

  const movePerson = (index: number, offset: -1 | 1) => {
    const targetIndex = index + offset
    if (targetIndex < 0 || targetIndex >= orderedPeople.length) return
    const reordered = [...orderedPeople]
    const [person] = reordered.splice(index, 1)
    reordered.splice(targetIndex, 0, person)
    void persistPeopleOrder(reordered)
  }

  const dropPerson = (targetIndex: number) => {
    const sourceIndex = orderedPeople.findIndex((person) => person.id === draggedPersonId)
    setDraggedPersonId(null)
    setDragOverPersonId(null)
    if (sourceIndex < 0 || sourceIndex === targetIndex) return
    const reordered = [...orderedPeople]
    const [person] = reordered.splice(sourceIndex, 1)
    reordered.splice(targetIndex, 0, person)
    void persistPeopleOrder(reordered)
  }

  const deleteCompany = async () => {
    if (!deleteTarget?.id) return
    setBusy('deleteCompany')
    setMessage('')
    try {
      await api(`/api/companies/${deleteTarget.id}`, mutation('DELETE'))
      if (selected?.id === deleteTarget.id) {
        const remaining = companies.filter((company) => company.id !== deleteTarget.id)
        if (remaining.length > 0) selectCompany(remaining[0])
        else startCreatingCompany()
      }
      setDeleteTarget(null)
      await refresh()
      setMessage('公司档案已删除。')
    } catch (error) {
      setMessage((error as Error).message)
      setDeleteTarget(null)
    } finally {
      setBusy('')
    }
  }

  const isCreating = companyMode === 'create'
  const currentCompanyName = draft.short_name || draft.full_name || '待填写公司'
  const basicInfoReady = Boolean(draft.full_name.trim() && draft.short_name.trim() && draft.stock_code.trim())
  const meetingDefaultsReady = Boolean(draft.default_mode.trim() && (draft.default_mode === '书面传签方式' || draft.default_venue.trim()))
  const scrollToCompanyStage = (id: string) => {
    document.getElementById(id)?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }

  return (
    <>
      <div className="company-page">
        <section className="company-switcher company-workspace-bar">
          <div className="company-switcher-title">
            <span className="company-mark">{(draft.short_name || draft.full_name || '公').slice(0, 1)}</span>
            <div>
              <p className="eyebrow">公司档案工作台</p>
              <strong>{isCreating ? '正在创建新公司' : `正在维护：${currentCompanyName}`}</strong>
              <small>{isCreating ? '先导入或填写公司资料，再保存并维护人员。' : `${draft.stock_code || '自定义公司'} · 所有修改只作用于当前公司。`}</small>
            </div>
          </div>
          <div className="company-mode-switch" aria-label="选择公司档案操作">
            <button
              type="button"
              className={!isCreating ? 'active' : ''}
              disabled={companies.length === 0}
              onClick={() => {
                setCompanyMode('existing')
                if (!selected && companies[0]) selectCompany(companies[0])
              }}
            >
              <Building2 size={16} />维护已有公司
            </button>
            <button type="button" className={isCreating ? 'active' : ''} onClick={startCreatingCompany}>
              <Plus size={16} />创建新公司
            </button>
          </div>
          {!isCreating && (
            <div className="company-picker-row">
              <label className="company-select">
                <span>选择要维护的公司</span>
                <select
                  value={selected?.id ? String(selected.id) : ''}
                  onChange={(event) => {
                    const company = companies.find((item) => String(item.id) === event.target.value)
                    if (company) selectCompany(company)
                  }}
                >
                  {companies.map((company) => (
                    <option key={company.id} value={company.id}>
                      {company.short_name || company.full_name} · {company.stock_code || '自定义'}
                    </option>
                  ))}
                </select>
              </label>
              {selected && (
                <button className="company-remove-button" type="button" onClick={() => setDeleteTarget(selected)} title="删除当前公司档案">
                  <Trash2 size={15} />删除当前公司
                </button>
              )}
            </div>
          )}
        </section>

        <nav className="company-workflow" aria-label="公司档案维护步骤">
          <button type="button" className="active" onClick={() => scrollToCompanyStage('company-basic-info')}>
            <span className="company-workflow-number">1</span>
            <span><strong>公司资料</strong><small>联网导入或手工填写</small></span>
            <b>{basicInfoReady ? '已填写' : '从这里开始'}</b>
          </button>
          <button type="button" onClick={() => scrollToCompanyStage('company-meeting-defaults')}>
            <span className="company-workflow-number">2</span>
            <span><strong>会议默认值</strong><small>确认召开方式和地点</small></span>
            <b>{meetingDefaultsReady ? '已填写' : '待确认'}</b>
          </button>
          <button type="button" disabled={!draft.id} onClick={() => scrollToCompanyStage('company-people')}>
            <span className="company-workflow-number">3</span>
            <span><strong>人员与委员会</strong><small>获取、核对并自定义名册</small></span>
            <b>{draft.id ? `${orderedPeople.length} 人` : '保存后开放'}</b>
          </button>
        </nav>

        <div className="content-column">
        <section className="panel company-editor-panel">
          <div className="panel-heading company-editor-heading">
            <div>
              <p className="eyebrow">{isCreating ? '创建流程' : '档案维护'}</p>
              <h2>{isCreating ? '创建公司档案' : `编辑${currentCompanyName}档案`}</h2>
              <small>{isCreating ? '完成公司资料和会议默认值后，保存即可进入人员维护。' : '先核对长期资料，再按需更新会议默认值或人员信息。'}</small>
            </div>
            <StatusPill tone={isCreating ? 'warn' : 'good'}>{isCreating ? '尚未保存' : '已保存公司'}</StatusPill>
          </div>
          <div className="company-lookup" id="company-basic-info">
            <div className="company-lookup-heading">
              <div>
                <span className="company-lookup-badge">步骤 1</span>
                <strong>{isCreating ? '先联网导入公司资料' : '需要时联网更新公司资料'}</strong>
              </div>
              <small>{isCreating ? '推荐使用。自动带入名称、证券代码和交易所，之后仍可修改。' : '可选操作。不会自动覆盖，选择检索结果后才会带入。'}</small>
            </div>
            <div className="search-bar company-search-bar">
              <span className="company-search-icon" aria-hidden="true"><Search size={20} /></span>
              <input aria-label="公司代码、简称或名称" value={query} onChange={(event) => setQuery(event.target.value)} onKeyDown={(event) => event.key === 'Enter' && runSearch()} placeholder="输入证券代码、公司简称或公司全称" />
              <button onClick={runSearch} disabled={busy === 'search'}><Search size={17} />{busy === 'search' ? '正在检索…' : '联网检索'}</button>
            </div>
          </div>
          {results.length > 0 && (
            <div className="search-results">
              {results.map((row) => <button key={`${row.stock_code}-${row.short_name}`} onClick={() => useSearchResult(row)}><span><strong>{row.short_name}</strong><small>{row.full_name || '披露全称待补充'}</small></span><span>{row.stock_code} · {row.exchange}</span></button>)}
            </div>
          )}
          <div className="section-heading archive-heading">
            <div><p className="eyebrow">步骤 1 · 手工核对</p><h3>公司基本资料</h3></div>
            <small>联网导入后也请核对；公司名称、代码和联系方式通常只需维护一次。</small>
          </div>
          <div className="form-grid company-archive-grid">
            <Field label="公司全称（以信息披露为准）" wide><input value={draft.full_name} onChange={(e) => setDraft({ ...draft, full_name: e.target.value })} placeholder="请选择联网结果或按公告填写完整公司名称" /></Field>
            <Field label="公司简称"><input value={draft.short_name} onChange={(e) => setDraft({ ...draft, short_name: e.target.value })} /></Field>
            <Field label="证券代码"><input value={draft.stock_code} maxLength={6} onChange={(e) => setDraft({ ...draft, stock_code: e.target.value.replace(/\D/g, '') })} /></Field>
            <Field label="交易所"><input value={draft.exchange} onChange={(e) => setDraft({ ...draft, exchange: e.target.value })} /></Field>
            <Field label="董事会届次"><select value={draft.board_term || BOARD_TERMS[0]} onChange={(e) => setDraft({ ...draft, board_term: e.target.value })}><SelectOptions values={BOARD_TERMS} current={draft.board_term} /></select></Field>
            <Field label="通知送达方式"><input value={draft.notice_delivery_method} onChange={(e) => setDraft({ ...draft, notice_delivery_method: e.target.value })} /></Field>
            <Field label="公司章程名称"><input value={draft.charter_name} onChange={(e) => setDraft({ ...draft, charter_name: e.target.value })} placeholder="留空时自动使用公司全称+章程" /></Field>
            <Field label="联系人（默认董事会秘书）"><input value={draft.contact_name} onChange={(e) => setDraft({ ...draft, contact_name: e.target.value })} /></Field>
            <Field label="IR 联系电话"><input value={draft.contact_phone} onChange={(e) => setDraft({ ...draft, contact_phone: e.target.value })} /></Field>
          </div>
          <div className="meeting-defaults-card" id="company-meeting-defaults">
            <div className="section-heading">
              <div><p className="eyebrow">步骤 2 · 每次会议优先确认</p><h3>会议默认值</h3></div>
              <small>新建会议时自动带入，召开方式或地点变化时在这里更新。</small>
            </div>
            <div className="form-grid">
              <Field label="默认召开方式" className="priority-field">
                <select value={MEETING_MODES.includes(draft.default_mode) ? draft.default_mode : '__custom__'} onChange={(e) => setDraft({ ...draft, default_mode: e.target.value === '__custom__' ? '' : e.target.value })}>
                  <SelectOptions values={MEETING_MODES} />
                  <option value="__custom__">自定义…</option>
                </select>
                {!MEETING_MODES.includes(draft.default_mode) && <input value={draft.default_mode} onChange={(e) => setDraft({ ...draft, default_mode: e.target.value })} placeholder="填写自定义召开方式" />}
              </Field>
              <Field label="默认会议地点" className="priority-field"><input value={draft.default_venue} onChange={(e) => setDraft({ ...draft, default_venue: e.target.value })} placeholder="每次会议前确认" /></Field>
            </div>
          </div>
          {message && <div className="message">{message}</div>}
          <div className="company-save-bar">
            <div>
              <strong>{draft.id ? '保存当前公司的档案修改' : '保存公司并继续维护人员'}</strong>
              <small>{draft.id ? '保存后，人员与委员会资料不会被清空。' : '保存成功后自动开放第 3 步“人员与委员会”。'}</small>
            </div>
            <button className="primary" onClick={save} disabled={busy === 'save' || !draft.full_name.trim()}>
              <Save size={17} />{busy === 'save' ? '正在保存…' : draft.id ? '保存档案修改' : '保存并进入下一步'}
            </button>
          </div>
        </section>

        {draft.id && (
          <section className="panel" id="company-people">
            <div className="panel-heading">
              <div><p className="eyebrow">步骤 3 · 董事、监事、高级管理人员与董事会秘书</p><h2>人员与委员会</h2><small>先联网获取候选名册，核对后再确认保存；也可以完全手工维护。</small></div>
              <button className="secondary" onClick={importPersonnel} disabled={busy === 'personnel' || !draft.stock_code}><RefreshCw size={17} />联网获取并预览</button>
            </div>
            {preview && (
              <div className="preview-card">
                <div className="preview-header">
                  <div><strong>待确认人员快照</strong><span>{preview.people?.length ?? 0} 人 · 推断届次 {preview.board_term || '未识别'}</span></div>
                  <button className="primary" onClick={confirmPersonnel} disabled={busy === 'confirm'}><CheckCircle2 size={17} />确认并保存</button>
                </div>
                <div className="diff-row">
                  <StatusPill tone="good">新增 {(preview.diff?.added ?? []).length}</StatusPill>
                  <StatusPill tone="warn">可能离任 {(preview.diff?.possibly_removed ?? []).length}</StatusPill>
                  <StatusPill>职务变化 {(preview.diff?.changed ?? []).length}</StatusPill>
                  <small>财经结构化数据仅作候选，须结合右侧官方公告确认。</small>
                </div>
                {preview.company_profile && <div className="profile-preview"><span>默认联系人：<strong>{preview.company_profile.contact_name || '未披露'}</strong></span><span>IR 电话：<strong>{preview.company_profile.contact_phone || '未披露'}</strong></span></div>}
                {preview.committee_source?.url && <div className="committee-source-note"><CheckCircle2 size={15} /><span>委员会名单取自官方公告：</span><a href={preview.committee_source.url} target="_blank">{preview.committee_source.title}</a></div>}
                <div className="preview-people preview-committee-people">
                  {(preview.people ?? []).map((person: Person, personIndex: number) => <div className="preview-person-card" key={`${person.name}-${person.roles.join()}`}><div className="preview-person-heading"><strong>{person.name}</strong>{person.categories.includes('director') && <StatusPill tone={directorKind(person) === 'independent' ? 'good' : 'neutral'}>{directorKind(person) === 'independent' ? '独立董事' : '非独立董事'}</StatusPill>}</div><small>{person.roles.join('、')}</small><div className="preview-committee-grid">{COMMITTEE_CONFIGS.map(([type, committee]) => { const isMember = (person.committee_memberships ?? []).includes(committee); const isChair = (person.committee_chairs ?? []).includes(committee); return <div key={type}><span>{committee}</span><label><input type="checkbox" checked={isMember} onChange={(event) => updatePreviewCommittee(personIndex, committee, event.target.checked)} />委员</label><label><input type="radio" name={`preview-${type}-chair`} checked={isChair} onChange={() => updatePreviewCommittee(personIndex, committee, true, true)} />召集人</label></div> })}</div></div>)}
                </div>
                {(preview.official_announcements ?? []).length > 0 && <details><summary>查看官方公告证据（{preview.official_announcements.length}）</summary>{preview.official_announcements.map((item: any) => <a key={item.url} href={item.url} target="_blank">{item.title}</a>)}</details>}
              </div>
            )}
            <div className="people-table">
              <div className="roster-order-note"><GripVertical size={14} />按住每行左侧手柄即可拖动排序；顺序会同步影响新建会议的签到册及董事签字页。</div>
              <div className="table-head"><span>顺序</span><span>姓名</span><span>职务</span><span>类别</span><span>来源</span><span /></div>
              {orderedPeople.map((person, index) => (
                <div
                  className={`table-row person-roster-row${draggedPersonId === person.id ? ' is-dragging' : ''}${dragOverPersonId === person.id && draggedPersonId !== person.id ? ' is-drag-over' : ''}`}
                  key={person.id}
                  onDragEnter={() => draggedPersonId !== null && setDragOverPersonId(person.id ?? null)}
                  onDragOver={(event) => {
                    if (draggedPersonId === null) return
                    event.preventDefault()
                    event.dataTransfer.dropEffect = 'move'
                  }}
                  onDrop={(event) => {
                    event.preventDefault()
                    dropPerson(index)
                  }}
                >
                  <div className="person-order-controls">
                    <span
                      className="person-drag-handle"
                      draggable={busy !== 'reorderPeople'}
                      title={`拖动${person.name}调整位置`}
                      aria-label={`拖动${person.name}调整位置`}
                      role="button"
                      tabIndex={0}
                      onDragStart={(event) => {
                        if (!person.id) return
                        event.dataTransfer.effectAllowed = 'move'
                        event.dataTransfer.setData('text/plain', String(person.id))
                        setDraggedPersonId(person.id)
                      }}
                      onDragEnd={() => {
                        setDraggedPersonId(null)
                        setDragOverPersonId(null)
                      }}
                    ><GripVertical size={15} /></span>
                    <span>{index + 1}</span>
                    <button type="button" title="上移" aria-label={`将${person.name}上移`} disabled={index === 0 || busy === 'reorderPeople'} onClick={() => movePerson(index, -1)}><ChevronUp size={14} /></button>
                    <button type="button" title="下移" aria-label={`将${person.name}下移`} disabled={index === orderedPeople.length - 1 || busy === 'reorderPeople'} onClick={() => movePerson(index, 1)}><ChevronDown size={14} /></button>
                  </div>
                  <strong>{person.name}{person.salutation}</strong>
                  <span>{person.roles.join('、')}</span>
                  <span>{person.categories.map((category) => category === 'director' ? (directorKind(person) === 'independent' ? '独立董事' : '非独立董事') : ({ supervisor: '监事', executive: '高级管理人员', secretary: '董事会秘书' }[category])).join(' / ')}</span>
                  <small>{person.source_kind}</small>
                  <button className="icon-button danger" onClick={() => deletePerson(person)}><Trash2 size={15} /></button>
                </div>
              ))}
              <div className="table-row add-person">
                <span className="new-person-order">新增</span>
                <input placeholder="姓名" value={personDraft.name} onChange={(e) => setPersonDraft({ ...personDraft, name: e.target.value })} />
                <input placeholder="职务，多个用逗号分隔" value={personDraft.roles.join(',')} onChange={(e) => setPersonDraft({ ...personDraft, roles: e.target.value.split(/[,，]/) })} />
                <select value={personDraft.categories[0] === 'director' ? (personDraft.director_kind || 'non_independent') : personDraft.categories[0]} onChange={(e) => { const value = e.target.value; setPersonDraft({ ...personDraft, categories: [(['independent', 'non_independent'].includes(value) ? 'director' : value) as PersonCategory], director_kind: value === 'independent' ? 'independent' : value === 'non_independent' ? 'non_independent' : '' }) }}><option value="independent">独立董事</option><option value="non_independent">非独立董事</option><option value="supervisor">监事</option><option value="executive">高级管理人员</option><option value="secretary">董事会秘书</option></select>
                <label className="check-inline"><input type="checkbox" checked={personDraft.is_chairperson} onChange={(e) => setPersonDraft({ ...personDraft, is_chairperson: e.target.checked })} />董事长</label>
                <button className="icon-button" onClick={addPerson}><Plus size={16} /></button>
              </div>
            </div>
            {COMMITTEE_CONFIGS.map(([meetingType, committee]) => {
              const eligibleDirectors = orderedPeople.filter((person) =>
                person.categories.includes('director')
                && (meetingType !== 'independent_director_meeting' || directorKind(person) === 'independent'),
              )
              const assignedMembers = eligibleDirectors
                .filter((person) => (person.committee_memberships ?? []).includes(committee))
                .sort((left, right) => {
                  const chairDifference = Number((right.committee_chairs ?? []).includes(committee))
                    - Number((left.committee_chairs ?? []).includes(committee))
                  if (chairDifference) return chairDifference
                  const independentDifference = Number(directorKind(right) === 'independent')
                    - Number(directorKind(left) === 'independent')
                  return independentDifference
                })
              const isEditing = editingCommittee === committee || assignedMembers.length === 0
              const visiblePeople = isEditing ? eligibleDirectors : assignedMembers
              return (
              <div className="committee-config-card" key={meetingType}>
                <div className="section-heading">
                  <div><p className="eyebrow">专门会议</p><h3>{committee}成员</h3></div>
                  <div className="committee-heading-actions">
                    <small>{assignedMembers.length > 0 ? `已确认 ${assignedMembers.length} 名成员` : '尚未配置成员'}</small>
                    {assignedMembers.length > 0 && <button className="secondary" type="button" onClick={() => setEditingCommittee(isEditing ? null : committee)}>{isEditing ? '完成调整' : '调整成员'}</button>}
                  </div>
                </div>
                <div className="committee-member-list">
                  {visiblePeople.map((person) => {
                    const isMember = (person.committee_memberships ?? []).includes(committee)
                    const isChair = (person.committee_chairs ?? []).includes(committee)
                    const memberLabel = meetingType === 'independent_director_meeting' ? '独立董事' : '委员'
                    return <div key={person.id}>
                      <strong>{person.name}{person.salutation}</strong>
                      <span>{person.roles.join('、') || '董事'}</span>
                      <label><input type="checkbox" checked={isMember} disabled={busy === 'committee'} onChange={(event) => updateCommittee(person, committee, event.target.checked)} />{memberLabel}</label>
                      <label><input type="radio" name={`${meetingType}-chair`} checked={isChair} disabled={busy === 'committee'} onChange={() => updateCommittee(person, committee, true, true)} />召集人</label>
                    </div>
                  })}
                </div>
              </div>
              )
            })}
          </section>
        )}
        </div>
      </div>
      {deleteTarget && (
        <ConfirmDialog
          title="删除公司档案"
          confirmLabel={busy === 'deleteCompany' ? '正在删除…' : '确认删除'}
          onConfirm={deleteCompany}
          onCancel={() => setDeleteTarget(null)}
        >
          <p>将删除“{deleteTarget.full_name || deleteTarget.short_name}”及其人员资料。已有会议资料的公司会受到保护，不会被误删。</p>
        </ConfirmDialog>
      )}
      {missingFields && (
        <ConfirmDialog
          title="公司信息尚未填写完整"
          onCancel={() => setMissingFields(null)}
          onConfirm={persistCompany}
        >
          <p>以下内容尚未填写，建议补充后再保存：</p>
          <div className="missing-field-list">
            {missingFields.map((field) => <span key={field}>{field}</span>)}
          </div>
          <small>这些信息不会阻止保存，但可能影响后续会议文件的完整性。</small>
        </ConfirmDialog>
      )}
    </>
  )
}

function DirectorVoteEditor({
  item,
  attendance,
  onChange,
  targetId,
}: {
  item: Votable
  attendance: Meeting['attendance']
  onChange: (updated: Votable) => void
  targetId?: string
}) {
  const votes = normalizedDirectorVotes(item, attendance)
  const update = (personId: number, choice: VoteChoice) => {
    const director_votes = { ...votes, [String(personId)]: choice }
    onChange(proposalWithDirectorVotes({ ...item, director_votes }, attendance))
  }
  return (
    <div className="director-vote-box" id={targetId}>
      <div className="vote-box-heading"><strong>逐人表决</strong><small>仅显示本次会议具有表决权且未缺席的人员。</small></div>
      <div className="director-vote-table">
        <div className="director-vote-head"><span>董事</span><span>表决选择</span><span>回避</span></div>
        {attendance.filter((attendee) => attendee.status !== 'absent').map((attendee) => {
          const choice = votes[String(attendee.person_id)]
          return (
            <div className="director-vote-row" key={attendee.person_id}>
              <strong>{attendee.person_name}</strong>
              <select value={choice} onChange={(event) => update(attendee.person_id, event.target.value as VoteChoice)}>
                {(Object.keys(VOTE_LABELS) as VoteChoice[]).map((value) => <option value={value} key={value}>{VOTE_LABELS[value]}</option>)}
              </select>
              <label><input type="checkbox" checked={choice === 'recuse'} onChange={(event) => update(attendee.person_id, event.target.checked ? 'recuse' : 'agree')} />回避</label>
            </div>
          )
        })}
      </div>
      <div className="vote-summary">
        {(Object.keys(VOTE_LABELS) as VoteChoice[]).map((choice) => <StatusPill key={choice}>{VOTE_LABELS[choice]} {Object.values(votes).filter((value) => value === choice).length}</StatusPill>)}
      </div>
    </div>
  )
}

function MeetingWizard({ companies, onSaved, resumeMeeting }: { companies: Company[]; onSaved: () => Promise<void>; resumeMeeting: Meeting | null }) {
  const [step, setStep] = useState(1)
  const [meeting, setMeeting] = useState<Meeting | null>(null)
  const [busy, setBusy] = useState('')
  const [message, setMessage] = useState('')
  const [messageTone, setMessageTone] = useState<'info' | 'error'>('info')
  const [validation, setValidation] = useState<Record<string, any> | null>(null)
  const [job, setJob] = useState<GenerationJob | null>(null)
  const jobPollFailures = useRef(0)
  const saveNoticeTimer = useRef<number | null>(null)
  const [highlightTarget, setHighlightTarget] = useState('')
  const [activeMeetingType, setActiveMeetingType] = useState<MeetingType>('board')
  const [collapsedProposals, setCollapsedProposals] = useState<Record<string, boolean>>({})
  const [copyProposalIndex, setCopyProposalIndex] = useState<number | null>(null)
  const [copyTargets, setCopyTargets] = useState<MeetingType[]>([])
  const [saveNotice, setSaveNotice] = useState('')

  useEffect(() => {
    if (!resumeMeeting) return
    const resumed = normalizeMeetingVotes(repairMeetingPersonIds(structuredClone(resumeMeeting), companies))
    setMeeting(resumed)
    setActiveMeetingType(selectedMeetingTypes(resumed)[0])
    setStep(3)
    setValidation(null)
    setJob(null)
    setMessage(resumeMeeting.status === 'generated' ? '已载入生成快照；如需修改，请从“会议资料”复制为新草稿。' : '已继续编辑会议草稿。')
    setMessageTone('info')
  }, [resumeMeeting, companies])

  useEffect(() => () => {
    if (saveNoticeTimer.current) window.clearTimeout(saveNoticeTimer.current)
  }, [])

  useEffect(() => {
    if (!highlightTarget) return
    const focusTimer = window.setTimeout(() => {
      const target = document.getElementById(highlightTarget)
      if (!target) return
      target.classList.add('validation-highlight')
      target.scrollIntoView({ behavior: 'smooth', block: 'center' })
      const control = target.matches('input, select, textarea, button')
        ? target as HTMLElement
        : target.querySelector<HTMLElement>('input, select, textarea, button, [contenteditable="true"]')
      control?.focus({ preventScroll: true })
      window.setTimeout(() => {
        target.classList.remove('validation-highlight')
        setHighlightTarget('')
      }, 2600)
    }, 80)
    return () => window.clearTimeout(focusTimer)
  }, [highlightTarget, step])

  const jumpToValidationError = (error: string) => {
    let targetStep = 3
    let targetId = 'proposal-list'
    if (meeting) {
      const errorMeetingType = selectedMeetingTypes(meeting)
        .find((type) => error.includes(`【${meetingTypeLabel(meeting, type)}】`))
      if (errorMeetingType) setActiveMeetingType(errorMeetingType)
    }
    if (error.includes('会议地点')) {
      targetStep = 2
      targetId = 'meeting-venue'
    } else if (error.includes('董事会届次')) {
      targetStep = 2
      targetId = 'meeting-board-term'
    } else if (error.includes('会议次数')) {
      targetStep = 2
      targetId = 'meeting-number'
    } else if (error.includes('至少需要填写一项议案')) {
      targetId = 'proposal-list'
    } else {
      const child = error.match(/子议案(\d+)\.(\d+)/)
      const proposal = error.match(/议案(\d+)/)
      if (child) {
        const parentIndex = Number(child[1])
        const childIndex = Number(child[2])
        targetId = error.includes('名称不能为空')
          ? `proposal-${parentIndex}-child-${childIndex}-title`
          : `proposal-${parentIndex}-child-${childIndex}-vote`
      } else if (proposal) {
        const proposalIndex = Number(proposal[1])
        targetId = error.includes('名称不能为空')
          ? `proposal-${proposalIndex}-title`
          : `proposal-${proposalIndex}-vote`
      }
    }
    setStep(targetStep)
    setHighlightTarget(targetId)
  }

  const activeAttendance = meeting ? attendanceFor(meeting, activeMeetingType) : []
  const activeProposals = meeting ? proposalsFor(meeting, activeMeetingType) : []
  const actualCount = useMemo(
    () => activeAttendance.filter((item) => item.status !== 'absent').length,
    [activeAttendance],
  )
  const selectedReviewMeetings = meeting
    ? selectedMeetingTypes(meeting)
      .filter((type) => type !== activeMeetingType)
      .map((type) => ({ type, label: meetingTypeLabel(meeting, type) }))
    : []
  const selectedMeetingBodyNames = new Set(
    meeting
      ? selectedMeetingTypes(meeting).flatMap((type) => [meetingTypeLabel(meeting, type), committeeTypeLabel(meeting, type)])
        .map(normalizedMeetingBodyName)
        .filter(Boolean)
      : [],
  )
  const reviewBodies = Array.from(new Set([...(meeting?.company_snapshot.committees ?? []), ...REVIEW_BODIES]))
    .filter((body) => !selectedMeetingBodyNames.has(normalizedMeetingBodyName(body)))

  const reviewOptionValue = (review: ProposalReview): string => {
    const selected = selectedReviewMeetings.find(({ type, label }) => (
      review.meeting_type === type
      || normalizedMeetingBodyName(review.body_name) === normalizedMeetingBodyName(label)
      || normalizedMeetingBodyName(review.body_name) === normalizedMeetingBodyName(committeeTypeLabel(meeting!, type))
    ))
    if (selected) return `meeting:${selected.type}`
    if (reviewBodies.includes(review.body_name)) return `body:${review.body_name}`
    return '__custom__'
  }

  const updateProposal = (index: number, patch: Partial<Proposal>) => {
    if (!meeting) return
    const proposals = [...activeProposals]
    proposals[index] = { ...proposals[index], ...patch }
    setMeeting(withProposalsFor(meeting, activeMeetingType, proposals))
  }

  const addChildProposal = (proposalIndex: number) => {
    if (!meeting) return
    const proposal = activeProposals[proposalIndex]
    const children = proposal.children ?? []
    updateProposal(proposalIndex, {
      children: [...children, newSubProposalForMeeting(meeting, activeMeetingType, children.length + 1)],
      vote: { agree: 0, oppose: 0, abstain: 0, recuse: 0 },
      director_votes: {},
      recused_person_ids: [],
      recused_person_names: [],
    })
  }

  const updateChildProposal = (proposalIndex: number, childIndex: number, patch: Partial<SubProposal>) => {
    if (!meeting) return
    const children = [...(activeProposals[proposalIndex].children ?? [])]
    children[childIndex] = { ...children[childIndex], ...patch }
    updateProposal(proposalIndex, { children })
  }

  const removeChildProposal = (proposalIndex: number, childIndex: number) => {
    if (!meeting) return
    const proposal = activeProposals[proposalIndex]
    const children = (proposal.children ?? [])
      .filter((_, index) => index !== childIndex)
      .map((child, index) => ({ ...child, order: index + 1 }))
    if (children.length) {
      updateProposal(proposalIndex, { children })
      return
    }
    updateProposal(
      proposalIndex,
      proposalWithDirectorVotes(
        {
          ...proposal,
          children: [],
          director_votes: {},
          recused_person_ids: [],
          recused_person_names: [],
        },
        activeAttendance,
      ),
    )
  }

  const addReview = (proposalIndex: number) => {
    if (!meeting) return
    const proposal = activeProposals[proposalIndex]
    const selectedTarget = selectedReviewMeetings[0]
    updateProposal(proposalIndex, {
      reviews: [
        ...proposal.reviews,
        {
          body_name: selectedTarget?.label || reviewBodies[0] || '',
          meeting_type: selectedTarget?.type,
          meeting_term: meeting.board_term || BOARD_TERMS[0],
          meeting_number: selectedTarget
            ? (meeting.meeting_numbers?.[selectedTarget.type] ?? MEETING_NUMBERS[0])
            : MEETING_NUMBERS[0],
          result: '审议通过',
          custom_text: '',
        },
      ],
    })
  }

  const updateReview = (proposalIndex: number, reviewIndex: number, patch: Partial<ProposalReview>) => {
    if (!meeting) return
    const reviews = [...activeProposals[proposalIndex].reviews]
    reviews[reviewIndex] = { ...reviews[reviewIndex], ...patch }
    updateProposal(proposalIndex, { reviews })
  }

  const removeReview = (proposalIndex: number, reviewIndex: number) => {
    if (!meeting) return
    updateProposal(proposalIndex, {
      reviews: activeProposals[proposalIndex].reviews.filter((_, index) => index !== reviewIndex),
    })
  }

  const copyProposalToMeetings = (proposalIndex: number) => {
    if (!meeting) return
    const source = activeProposals[proposalIndex]
    if (!source?.title.trim() || copyTargets.length === 0) return
    let next = meeting
    const copiedLabels: string[] = []
    for (const targetType of copyTargets) {
      const targetProposals = proposalsFor(next, targetType)
      if (targetProposals.some((proposal) => proposal.title.trim() === source.title.trim())) continue
      const copied = copyProposalForMeeting(next, source, targetType)
      next = withProposalsFor(next, targetType, [...targetProposals, copied])
      copiedLabels.push(meetingTypeLabel(next, targetType))
    }
    setMeeting(next)
    setCopyProposalIndex(null)
    setCopyTargets([])
    setMessage(copiedLabels.length
      ? `已将该议案复制到：${copiedLabels.join('、')}。后续增删和编辑彼此独立。`
      : '未复制：目标会议已有同名议案。')
    setMessageTone(copiedLabels.length ? 'info' : 'error')
  }

  const chooseCompany = (company: Company) => {
    const created = meetingForCompany(company)
    setMeeting(created)
    setActiveMeetingType('board')
    setStep(2)
    setValidation(null)
    setJob(null)
  }

  const toggleMeetingType = (meetingType: MeetingType, checked: boolean) => {
    if (!meeting) return
    const currentTypes = selectedMeetingTypes(meeting)
    if (!checked) {
      if (currentTypes.length === 1) {
        setMessage('至少保留一个会议机构。')
        setMessageTone('error')
        return
      }
      const meetingTypes = currentTypes.filter((type) => type !== meetingType)
      const primary = meetingTypes[0]
      const next = normalizeMeetingVotes({ ...meeting, meeting_types: meetingTypes, meeting_type: primary })
      setMeeting(next)
      if (activeMeetingType === meetingType) setActiveMeetingType(primary)
      setValidation(null)
      return
    }
    if (currentTypes.includes(meetingType)) {
      setActiveMeetingType(meetingType)
      return
    }
    const rebuilt = meetingForCompany({
      ...meeting.company_snapshot,
      id: meeting.company_id,
      people: meeting.people_snapshot,
    }, meetingType)
    const next = normalizeMeetingVotes({
      ...meeting,
      meeting_types: [...currentTypes, meetingType],
      meeting_numbers: { ...(meeting.meeting_numbers ?? {}), [meetingType]: rebuilt.meeting_number },
      convener_names: { ...(meeting.convener_names ?? {}), [meetingType]: rebuilt.convener_name },
      host_names: { ...(meeting.host_names ?? {}), [meetingType]: rebuilt.host_name },
      attendance_by_type: { ...(meeting.attendance_by_type ?? {}), [meetingType]: rebuilt.attendance },
      proposals_by_type: {
        ...(meeting.proposals_by_type ?? {}),
        [meetingType]: meeting.proposals_by_type?.[meetingType] ?? [],
      },
    })
    setMeeting(next)
    setActiveMeetingType(meetingType)
    setValidation(null)
    const membership = SPECIAL_MEETING_MEMBERSHIP[meetingType]
    setMessage(membership && rebuilt.attendance.length === 0
      ? `尚未配置${membership}成员，请先到“公司与人员”中勾选。`
      : `已加入${meetingTypeLabel(next, meetingType)}，该会议议案列表为空；可单独新增，或从其他已选会议复制议案。`)
    setMessageTone(membership && rebuilt.attendance.length === 0 ? 'error' : 'info')
  }

  const saveMeeting = async (): Promise<Meeting | null> => {
    if (!meeting) return null
    const normalizedMeeting = normalizeMeetingVotes(meeting)
    setMeeting(normalizedMeeting)
    setBusy('save')
    setMessage('')
    try {
      const saved = normalizedMeeting.id
        ? await api<Meeting>(`/api/meetings/${normalizedMeeting.id}`, mutation('PUT', normalizedMeeting))
        : await api<Meeting>('/api/meetings', mutation('POST', normalizedMeeting))
      setMeeting(saved)
      await onSaved()
      setMessage('会议草稿已保存。')
      setMessageTone('info')
      setSaveNotice(`已保存 ${new Date().toLocaleTimeString('zh-CN', { hour12: false })}`)
      if (saveNoticeTimer.current) window.clearTimeout(saveNoticeTimer.current)
      saveNoticeTimer.current = window.setTimeout(() => setSaveNotice(''), 4000)
      return saved
    } catch (error) {
      setMessage((error as Error).message)
      setMessageTone('error')
      return null
    } finally {
      setBusy('')
    }
  }

  const exportProposalsAsText = () => {
    if (!meeting || activeProposals.length === 0) {
      setMessage('请先添加议案，再导出 TXT。')
      setMessageTone('error')
      return
    }
    const sections = activeProposals.map((proposal, index) => {
      const parentNumber = (proposal.children ?? []).length ? `${index + 1}.00` : `${index + 1}`
      const body = bodyJsonToPlainText(proposal.body_json as Record<string, any>).trim()
      const children = (proposal.children ?? [])
        .map((child, childIndex) => `${index + 1}.${String(childIndex + 1).padStart(2, '0')} ${child.title}`)
        .join('\r\n')
      return [
        `${parentNumber} ${proposal.title}`,
        body,
        children,
      ].filter(Boolean).join('\r\n\r\n')
    })
    const content = sections.join('\r\n\r\n--------------------------------\r\n\r\n')
    const blob = new Blob([`\uFEFF${content}`], { type: 'text/plain;charset=utf-8' })
    const url = URL.createObjectURL(blob)
    const anchor = document.createElement('a')
    const companyName = meeting.company_snapshot.short_name || meeting.company_snapshot.full_name || '会议'
    anchor.href = url
    anchor.download = `${companyName}-${meetingTypeLabel(meeting, activeMeetingType)}议案.txt`.replace(/[\\/:*?"<>|]/g, '-')
    document.body.appendChild(anchor)
    anchor.click()
    anchor.remove()
    window.setTimeout(() => URL.revokeObjectURL(url), 1000)
    setMessage('议案 TXT 已导出。')
    setMessageTone('info')
  }

  const checkMeeting = async () => {
    const saved = await saveMeeting()
    if (!saved?.id) return
    setBusy('validate')
    try {
      const result = await api<Record<string, any>>(`/api/meetings/${saved.id}/validate`, mutation('POST'))
      setValidation(result)
      setMessage(
        result.valid
          ? '检查通过，可以生成全套会议文件。'
          : `检查发现 ${(result.errors ?? []).length} 个问题，请根据提示修改。`,
      )
      setMessageTone(result.valid ? 'info' : 'error')
      setStep(4)
      window.requestAnimationFrame(() => window.scrollTo({ top: 0, behavior: 'smooth' }))
    } catch (error) {
      setMessage((error as Error).message)
      setMessageTone('error')
    } finally {
      setBusy('')
    }
  }

  const generate = async () => {
    if (!meeting?.id) return
    setBusy('generate')
    try {
      const created = await api<GenerationJob>(`/api/meetings/${meeting.id}/generate`, mutation('POST'))
      setJob(created)
      jobPollFailures.current = 0
      setMessage(selectedMeetingTypes(meeting).length > 1
        ? '已开始生成组合会议文件；将跳过逐份 Word 检查，避免长时间等待。'
        : '已开始生成，正在调用 Word 检查排版。')
      setMessageTone('info')
    } catch (error) {
      setMessage((error as Error).message)
      setMessageTone('error')
      setBusy('')
    }
  }

  const openJobFolder = async () => {
    if (!job) return
    try {
      const result = await api<{ path: string }>(`/api/generation-jobs/${job.id}/open-folder`, mutation('POST'))
      setMessage(`已打开生成文件夹：${result.path}`)
      setMessageTone('info')
    } catch (error) {
      setMessage((error as Error).message)
      setMessageTone('error')
    }
  }

  const exportJobZip = async () => {
    if (!job) return
    try {
      const result = await api<{ path: string }>(`/api/generation-jobs/${job.id}/export-zip`, mutation('POST'))
      if (result.path) {
        setMessage(`ZIP 已保存到：${result.path}`)
        setMessageTone('info')
      } else {
        setMessage('已取消保存 ZIP。')
        setMessageTone('info')
      }
    } catch (error) {
      setMessage((error as Error).message)
      setMessageTone('error')
    }
  }

  const returnToProposalEditing = async () => {
    if (!meeting?.id || (meeting.status !== 'generated' && job?.status !== 'completed')) {
      setStep(3)
      return
    }
    setBusy('copy')
    try {
      const copy = await api<Meeting>(`/api/meetings/${meeting.id}/copy-for-edit`, mutation('POST'))
      setMeeting(copy)
      setJob(null)
      setValidation(null)
      setStep(3)
      setMessage('已从生成快照复制为可编辑草稿。')
      setMessageTone('info')
      await onSaved()
    } catch (error) {
      setMessage((error as Error).message)
      setMessageTone('error')
    } finally {
      setBusy('')
    }
  }

  useEffect(() => {
    if (!job || !['queued', 'running'].includes(job.status)) return
    const timer = window.setInterval(async () => {
      try {
        const current = await api<GenerationJob>(`/api/generation-jobs/${job.id}`)
        jobPollFailures.current = 0
        setJob(current)
        if (['completed', 'failed'].includes(current.status)) {
          setBusy('')
          window.clearInterval(timer)
          await onSaved()
        }
      } catch (error) {
        jobPollFailures.current += 1
        if (jobPollFailures.current >= 3) {
          setBusy('')
          window.clearInterval(timer)
          setMessage(`无法获取生成状态：${(error as Error).message}。已停止等待，请检查程序连接后重试。`)
          setMessageTone('error')
        }
      }
    }, 1800)
    return () => window.clearInterval(timer)
  }, [job, onSaved])

  if (!meeting) {
    return (
      <section className="panel select-company-page">
        <p className="eyebrow">会议向导 · 步骤 1</p>
        <h2>选择公司</h2>
        <p className="lead">选择后会自动带入公司届次、人员、联系人、默认地点和召开方式。</p>
        {companies.length === 0 && <div className="empty-state"><Building2 /><p>请先维护公司档案</p></div>}
        <div className="company-card-grid">
          {companies.map((company) => <button key={company.id} onClick={() => chooseCompany(company)}><span className="company-mark">{(company.short_name || company.full_name)[0]}</span><strong>{company.short_name || company.full_name}</strong><small>{company.stock_code || '自定义'} · {company.people?.filter((p) => p.categories.includes('director')).length ?? 0} 名董事</small></button>)}
        </div>
      </section>
    )
  }

  return (
    <div className="wizard-page">
      <div className="wizard-progress">
        {['选择公司', '会议信息', '议案与表决', '检查生成'].map((label, index) => <div className={step >= index + 1 ? 'active' : ''} key={label}><span>{index + 1}</span><strong>{label}</strong></div>)}
      </div>

      {step === 2 && (
        <section className="panel">
          <div className="panel-heading"><div><p className="eyebrow">{meeting.company_snapshot.full_name}</p><h2>会议基本信息</h2></div><button className="secondary" onClick={saveMeeting}><Save size={17} />保存草稿</button></div>
          <div className="form-grid">
            <Field label="会议组合（可多选）" wide>
              <div className="meeting-type-selector">
                {(Object.entries(MEETING_TYPE_LABELS) as [MeetingType, string][]).map(([type, label]) => (
                  <label className={selectedMeetingTypes(meeting).includes(type) ? 'selected' : ''} key={type}>
                    <input type="checkbox" checked={selectedMeetingTypes(meeting).includes(type)} onChange={(event) => toggleMeetingType(type, event.target.checked)} />
                    <span>{label}</span>
                  </label>
                ))}
              </div>
              <small>多选后，各会议的议案、出席和表决均独立保存；议案填写后可按需复制到其他已选会议。</small>
            </Field>
            {selectedMeetingTypes(meeting).length > 1 && (
              <div className="meeting-session-switcher wide">
                <div className="meeting-session-switcher-heading">
                  <span>分会议填写</span>
                  <strong>选择当前填写的会议</strong>
                  <small>下方的会议名称、次数、召集人和主持人，仅保存到所选会议。</small>
                </div>
                <div className="meeting-session-options" role="tablist" aria-label="选择当前填写的会议">
                  {selectedMeetingTypes(meeting).map((type, index) => {
                    const active = activeMeetingType === type
                    return (
                      <button
                        type="button"
                        role="tab"
                        aria-selected={active}
                        className={active ? 'active' : ''}
                        key={type}
                        title={meetingTypeLabel(meeting, type)}
                        onClick={() => setActiveMeetingType(type)}
                      >
                        <span className="meeting-session-order">{index + 1}</span>
                        <span className="meeting-session-copy">
                          <strong>{meetingTypeLabel(meeting, type)}</strong>
                          <small>{active ? '正在填写此会议' : '点击切换到此会议'}</small>
                        </span>
                        {active ? <CheckCircle2 size={17} /> : <ChevronRight size={17} />}
                      </button>
                    )
                  })}
                </div>
              </div>
            )}
            <Field label="会议名称（可自定义）"><input value={meeting.meeting_labels?.[activeMeetingType] ?? ''} onChange={(e) => setMeeting({ ...meeting, meeting_labels: { ...(meeting.meeting_labels ?? {}), [activeMeetingType]: e.target.value } })} placeholder={MEETING_TYPE_LABELS[activeMeetingType]} /></Field>
            {activeMeetingType !== 'board' && <Field label="委员会名称（可自定义）"><input value={meeting.committee_labels?.[activeMeetingType] ?? ''} onChange={(e) => setMeeting({ ...meeting, committee_labels: { ...(meeting.committee_labels ?? {}), [activeMeetingType]: e.target.value } })} placeholder={SPECIAL_MEETING_MEMBERSHIP[activeMeetingType] || '填写委员会名称'} /></Field>}
            <Field id="meeting-board-term" label="董事会届次"><select value={meeting.board_term || BOARD_TERMS[0]} onChange={(e) => setMeeting({ ...meeting, board_term: e.target.value })}><SelectOptions values={BOARD_TERMS} current={meeting.board_term} /></select></Field>
            <Field id="meeting-number" label={`${meetingTypeLabel(meeting, activeMeetingType)}会议次数`}><select value={meeting.meeting_numbers?.[activeMeetingType] ?? meeting.meeting_number ?? MEETING_NUMBERS[0]} onChange={(e) => setMeeting({ ...meeting, meeting_number: activeMeetingType === selectedMeetingTypes(meeting)[0] ? e.target.value : meeting.meeting_number, meeting_numbers: { ...(meeting.meeting_numbers ?? {}), [activeMeetingType]: e.target.value } })}><SelectOptions values={MEETING_NUMBERS} current={meeting.meeting_numbers?.[activeMeetingType] ?? meeting.meeting_number} /></select></Field>
            <Field label="召开时间"><input type="datetime-local" value={meeting.held_at.slice(0, 16)} onChange={(e) => setMeeting({ ...meeting, held_at: e.target.value })} /></Field>
            <Field label="通知日期"><input type="date" value={meeting.notice_at.slice(0, 10)} onChange={(e) => setMeeting({ ...meeting, notice_at: e.target.value })} /></Field>
            <Field label="召开方式">
              <select value={MEETING_MODES.includes(meeting.mode) ? meeting.mode : '__custom__'} onChange={(e) => setMeeting({ ...meeting, mode: e.target.value === '__custom__' ? '' : e.target.value })}><SelectOptions values={MEETING_MODES} /><option value="__custom__">自定义…</option></select>
              {!MEETING_MODES.includes(meeting.mode) && <input value={meeting.mode} onChange={(e) => setMeeting({ ...meeting, mode: e.target.value })} placeholder="填写自定义召开方式" />}
            </Field>
            <Field id="meeting-venue" label="会议地点"><input value={meeting.venue} disabled={meeting.mode === '书面传签方式'} onChange={(e) => setMeeting({ ...meeting, venue: e.target.value })} placeholder={meeting.mode === '书面传签方式' ? '书面传签时自动标记为不适用' : ''} /></Field>
            <Field label={`${meetingTypeLabel(meeting, activeMeetingType)}召集人`}><input value={meeting.convener_names?.[activeMeetingType] ?? meeting.convener_name} onChange={(e) => setMeeting({ ...meeting, convener_name: activeMeetingType === selectedMeetingTypes(meeting)[0] ? e.target.value : meeting.convener_name, convener_names: { ...(meeting.convener_names ?? {}), [activeMeetingType]: e.target.value } })} /></Field>
            <Field label={`${meetingTypeLabel(meeting, activeMeetingType)}主持人`}><input value={meeting.host_names?.[activeMeetingType] ?? meeting.host_name} onChange={(e) => setMeeting({ ...meeting, host_name: activeMeetingType === selectedMeetingTypes(meeting)[0] ? e.target.value : meeting.host_name, host_names: { ...(meeting.host_names ?? {}), [activeMeetingType]: e.target.value } })} /></Field>
            <Field label="记录人"><input value={meeting.recorder_name} onChange={(e) => setMeeting({ ...meeting, recorder_name: e.target.value })} /></Field>
            <Field label="会议联系人"><input value={meeting.contact_name} onChange={(e) => setMeeting({ ...meeting, contact_name: e.target.value })} /></Field>
            <Field label="联系电话"><input value={meeting.contact_phone} onChange={(e) => setMeeting({ ...meeting, contact_phone: e.target.value })} /></Field>
            <Field label="通知送达方式"><input value={meeting.notice_delivery_method} onChange={(e) => setMeeting({ ...meeting, notice_delivery_method: e.target.value })} /></Field>
            <Field label="其他说明" wide><textarea rows={3} value={meeting.custom_note} onChange={(e) => setMeeting({ ...meeting, custom_note: e.target.value })} /></Field>
          </div>
          <h3 className="section-title"><Users size={18} />{meetingTypeLabel(meeting, activeMeetingType)}{meetingParticipantLabel(activeMeetingType)}出席情况 <StatusPill>{actualCount}/{activeAttendance.length} 人参与</StatusPill></h3>
          <div className="attendance-grid">
            {activeAttendance.map((item, index) => (
              <div key={item.person_id}><strong>{item.person_name}</strong><select value={item.status} onChange={(e) => { const attendance = [...activeAttendance]; attendance[index] = { ...item, status: e.target.value as any }; setMeeting({ ...meeting, attendance: activeMeetingType === selectedMeetingTypes(meeting)[0] ? attendance : meeting.attendance, attendance_by_type: { ...(meeting.attendance_by_type ?? {}), [activeMeetingType]: attendance } }) }}><option value="onsite">现场出席</option><option value="remote">通讯出席</option><option value="proxy">委托出席</option><option value="absent">缺席</option></select></div>
            ))}
          </div>
          {message && <div className={`message ${messageTone}`}>{message}</div>}
          <div className="wizard-actions"><button className="secondary" onClick={() => { setMeeting(null); setStep(1) }}><ChevronLeft size={17} />重选公司</button><button className="primary" onClick={() => { setActiveMeetingType(selectedMeetingTypes(meeting)[0]); setStep(3) }}>下一步：填写议案<ChevronRight size={17} /></button></div>
        </section>
      )}

      {step === 3 && (
        <div className="proposal-page" id="proposal-list">
          <div className="proposal-list-head">
            <div><p className="eyebrow">步骤 3</p><h2>议案与表决</h2></div>
            <div className="proposal-page-actions">
              <button className="primary add-proposal-primary" onClick={() => setMeeting(withProposalsFor(meeting, activeMeetingType, [...activeProposals, newProposalForMeeting(meeting, activeMeetingType)]))}><Plus size={18} />添加议案</button>
              <button className="secondary" onClick={saveMeeting} disabled={Boolean(busy)}><Save size={17} />{busy === 'save' ? '正在保存…' : '保存议案'}</button>
              {saveNotice && <span className="save-success"><CheckCircle2 size={15} />{saveNotice}</span>}
              <button className="secondary" onClick={exportProposalsAsText}><Download size={17} />导出 TXT</button>
            </div>
          </div>
          {selectedMeetingTypes(meeting).length > 1 && <div className="meeting-vote-context"><strong>正在编辑议案：</strong><div className="meeting-type-tabs">{selectedMeetingTypes(meeting).map((type) => <button type="button" className={activeMeetingType === type ? 'active' : ''} key={type} onClick={() => { setActiveMeetingType(type); setCopyProposalIndex(null); setCopyTargets([]) }}>{meetingTypeLabel(meeting, type)} <span>{proposalsFor(meeting, type).length}</span></button>)}</div><small>各会议议案独立；可将当前议案复制到其他已选会议，复制后分别编辑。</small></div>}
          {activeProposals.length === 0 && <section className="panel empty-state"><ClipboardList /><p>{meetingTypeLabel(meeting, activeMeetingType)}尚未添加议案</p><small>可直接添加，或切换到其他会议后使用“复制到其他已选会议”。</small></section>}
          {activeProposals.map((proposal, index) => (
            <section className="panel proposal-card" key={`${activeMeetingType}-${proposal.order}`}>
              <div className="proposal-number">{String(index + 1).padStart(2, '0')}</div>
              <div className="proposal-content">
                <div className="panel-heading"><Field id={`proposal-${index + 1}-title`} label="议案名称" wide><input value={proposal.title} onChange={(e) => updateProposal(index, { title: e.target.value })} placeholder="关于……的议案" /></Field><div className="proposal-heading-actions"><button className="icon-button" type="button" onClick={() => { const key = `${activeMeetingType}-${proposal.order}`; setCollapsedProposals((current) => ({ ...current, [key]: !current[key] })) }} title={collapsedProposals[`${activeMeetingType}-${proposal.order}`] ? '展开议案' : '折叠议案'}>{collapsedProposals[`${activeMeetingType}-${proposal.order}`] ? <ChevronDown size={17} /> : <ChevronUp size={17} />}</button><button className="icon-button danger" onClick={() => setMeeting(withProposalsFor(meeting, activeMeetingType, activeProposals.filter((_, i) => i !== index)))}><Trash2 size={17} /></button></div></div>
                {!collapsedProposals[`${activeMeetingType}-${proposal.order}`] && <>
                <Field label="议案正文（纯文本）" wide>
                  <textarea
                    className="proposal-plain-text"
                    rows={8}
                    value={bodyJsonToPlainText(proposal.body_json as Record<string, any>)}
                    onChange={(event) => updateProposal(index, { body_json: plainTextToBodyJson(event.target.value) })}
                    placeholder="请输入议案正文。仅保存纯文本，不带项目符号、编号、表格或其他格式。"
                  />
                  <small className="plain-text-hint">仅支持纯文本；换行会原样保留并映射为 Word 段落。</small>
                </Field>
                {(proposal.children ?? []).length === 0 ? (
                  <DirectorVoteEditor
                    item={proposal}
                    attendance={activeAttendance}
                    targetId={`proposal-${index + 1}-vote`}
                    onChange={(updated) => updateProposal(index, updated)}
                  />
                ) : (
                  <div className="mother-proposal-note">
                    <strong>母议案不单独表决</strong>
                    <span>表决结果由下列子议案分别记录，文件中按 {index + 1}.01、{index + 1}.02… 编号。</span>
                  </div>
                )}
                <div className="subproposal-list">
                  {(proposal.children ?? []).map((child, childIndex) => (
                    <div className="subproposal-card" key={childIndex}>
                      <div className="subproposal-heading">
                        <strong>子议案 {index + 1}.{String(childIndex + 1).padStart(2, '0')}</strong>
                        <button className="icon-button danger" type="button" onClick={() => removeChildProposal(index, childIndex)} title="删除子议案"><Trash2 size={15} /></button>
                      </div>
                      <Field id={`proposal-${index + 1}-child-${childIndex + 1}-title`} label="子议案名称" wide><input value={child.title} onChange={(event) => updateChildProposal(index, childIndex, { title: event.target.value })} placeholder="关于……的子议案" /></Field>
                      <DirectorVoteEditor
                        item={child}
                        attendance={activeAttendance}
                        targetId={`proposal-${index + 1}-child-${childIndex + 1}-vote`}
                        onChange={(updated) => updateChildProposal(index, childIndex, updated)}
                      />
                    </div>
                  ))}
                  <button className="secondary add-subproposal" type="button" onClick={() => addChildProposal(index)}><Plus size={15} />添加子议案</button>
                </div>
                {selectedMeetingTypes(meeting).length > 1 && <div className="proposal-copy-box">
                  <button
                    className="secondary copy-proposal-button"
                    type="button"
                    disabled={!proposal.title.trim()}
                    onClick={() => {
                      const opening = copyProposalIndex !== index
                      setCopyProposalIndex(opening ? index : null)
                      setCopyTargets([])
                    }}
                  ><Plus size={15} />复制到其他已选会议</button>
                  {copyProposalIndex === index && <div className="proposal-copy-panel">
                    <strong>选择目标会议</strong>
                    <small>复制后为独立议案，后续修改或删除不会影响当前议案。</small>
                    <div className="proposal-copy-targets">{selectedMeetingTypes(meeting).filter((type) => type !== activeMeetingType).map((type) => {
                      const duplicate = proposalsFor(meeting, type).some((item) => item.title.trim() === proposal.title.trim())
                      return <label key={type} className={duplicate ? 'disabled' : ''}><input type="checkbox" disabled={duplicate} checked={copyTargets.includes(type)} onChange={(event) => setCopyTargets((current) => event.target.checked ? [...current, type] : current.filter((item) => item !== type))} /><span>{meetingTypeLabel(meeting, type)}</span>{duplicate && <em>已有同名议案</em>}</label>
                    })}</div>
                    <div className="proposal-copy-actions"><button className="secondary" type="button" onClick={() => { setCopyProposalIndex(null); setCopyTargets([]) }}>取消</button><button className="primary" type="button" disabled={copyTargets.length === 0} onClick={() => copyProposalToMeetings(index)}>确认复制</button></div>
                  </div>}
                </div>}
                <div className="options-row">
                  {activeMeetingType !== 'board' && <label><input type="checkbox" checked={proposal.submit_to_board} onChange={(e) => updateProposal(index, { submit_to_board: e.target.checked })} />需提交董事会审议</label>}
                  <label><input type="checkbox" checked={proposal.submit_to_shareholders} onChange={(e) => updateProposal(index, { submit_to_shareholders: e.target.checked })} />需提交股东会审议</label>
                  <label><input type="checkbox" checked={proposal.reviews.length > 0} onChange={(e) => e.target.checked ? addReview(index) : updateProposal(index, { reviews: [] })} />需要其他会议审议</label>
                </div>
                {proposal.reviews.length > 0 && <div className="review-list">
                  {proposal.reviews.map((review, reviewIndex) => (
                    <div className="review-grid" key={reviewIndex}>
                      <select value={reviewOptionValue(review)} onChange={(event) => {
                        const value = event.target.value
                        if (value.startsWith('meeting:')) {
                          const type = value.slice(8) as MeetingType
                          updateReview(index, reviewIndex, {
                            meeting_type: type,
                            body_name: meetingTypeLabel(meeting, type),
                            meeting_term: meeting.board_term || BOARD_TERMS[0],
                            meeting_number: meeting.meeting_numbers?.[type] ?? MEETING_NUMBERS[0],
                          })
                        } else if (value.startsWith('body:')) {
                          updateReview(index, reviewIndex, { meeting_type: undefined, body_name: value.slice(5) })
                        } else {
                          updateReview(index, reviewIndex, { meeting_type: undefined, body_name: '' })
                        }
                      }}>
                        {selectedReviewMeetings.length > 0 && <optgroup label="本次已选会议">{selectedReviewMeetings.map(({ type, label }) => <option key={type} value={`meeting:${type}`}>{label}</option>)}</optgroup>}
                        {reviewBodies.length > 0 && <optgroup label="其他会议">{reviewBodies.map((body) => <option key={body} value={`body:${body}`}>{body}</option>)}</optgroup>}
                        <option value="__custom__">自定义会议…</option>
                      </select>
                      <select value={review.meeting_term} onChange={(e) => updateReview(index, reviewIndex, { meeting_term: e.target.value })}><SelectOptions values={BOARD_TERMS} current={review.meeting_term} /></select>
                      <select value={review.meeting_number} onChange={(e) => updateReview(index, reviewIndex, { meeting_number: e.target.value })}><SelectOptions values={MEETING_NUMBERS} current={review.meeting_number} /></select>
                      <select value={['审议通过', '未通过', '无需表决', '其他'].includes(review.result) ? review.result : '其他'} onChange={(e) => updateReview(index, reviewIndex, { result: e.target.value, custom_text: e.target.value === '其他' ? review.custom_text : '' })}><option>审议通过</option><option>未通过</option><option>无需表决</option><option>其他</option></select>
                      <button className="icon-button danger" onClick={() => removeReview(index, reviewIndex)} title="删除该会议"><Trash2 size={15} /></button>
                      {reviewOptionValue(review) === '__custom__' && <input className="review-custom" value={review.body_name} onChange={(e) => updateReview(index, reviewIndex, { body_name: e.target.value })} placeholder="填写自定义会议名称" />}
                      {review.result === '其他' && <input className="review-custom" value={review.custom_text} onChange={(e) => updateReview(index, reviewIndex, { custom_text: e.target.value })} placeholder="自定义审议结果" />}
                    </div>
                  ))}
                  <button className="secondary add-review" onClick={() => addReview(index)}><Plus size={15} />添加其他会议</button>
                </div>}
                </>}
              </div>
            </section>
          ))}
          {message && <div className={`message ${messageTone}`}>{message}</div>}
          <div className="wizard-actions"><button className="secondary" onClick={() => setStep(2)}><ChevronLeft size={17} />返回会议信息</button><button className="primary" onClick={checkMeeting} disabled={Boolean(busy)}>{busy ? <LoaderCircle className="spin" size={17} /> : null}{busy === 'save' ? '正在保存…' : busy === 'validate' ? '正在检查…' : '检查并生成'}{!busy && <ChevronRight size={17} />}</button></div>
        </div>
      )}

      {step === 4 && (
        <section className="panel review-page">
          <div className="panel-heading"><div><p className="eyebrow">步骤 4</p><h2>检查生成</h2></div>{validation?.valid ? <StatusPill tone="good">校验通过</StatusPill> : <StatusPill tone="bad">需要修改</StatusPill>}</div>
          <div className="summary-grid">
            <div><span>公司</span><strong>{meeting.company_snapshot.full_name}</strong></div>
            <div><span>会议</span><strong>{meetingName(meeting)}</strong></div>
            <div><span>议案</span><strong>{proposalCountSummary(meeting)}</strong></div>
            <div><span>会议机构</span><strong>{selectedMeetingTypes(meeting).length} 个</strong></div>
            <div className="wide"><span>各会议参与人数</span><strong>{selectedMeetingTypes(meeting).map((type) => `${meetingTypeLabel(meeting, type)} ${attendanceFor(meeting, type).filter((item) => item.status !== 'absent').length}/${attendanceFor(meeting, type).length} 人`).join('；')}</strong></div>
          </div>
          {(validation?.errors ?? []).map((error: string) => (
            <button type="button" className="validation-error" key={error} onClick={() => jumpToValidationError(error)}>
              <AlertCircle size={17} />
              <span>{error}</span>
              <span className="validation-jump">前往修改<ChevronRight size={15} /></span>
            </button>
          ))}
          {(validation?.warnings ?? []).map((warning: string) => <div className="validation-warning" key={warning}>{warning}</div>)}
          {selectedMeetingTypes(meeting).includes('board') && <label className="host-script-option"><input type="checkbox" checked={meeting.include_host_script} onChange={(e) => setMeeting({ ...meeting, include_host_script: e.target.checked })} /><span><strong>同时生成董事会主持人串词</strong><small>按主持人串词模板自动更新会议和议案内容；主持人默认公司董事长，可在“会议信息”中自定义。</small></span></label>}
          <div className="output-list">
            {['01 会议通知（含回执和授权委托书）', '02 会议议程', `03 议案文件（${proposalCountSummary(meeting)}）`, '04 签到册', '05 空白表决票', '06 会议决议', '07 会议记录'].map((item) => <div key={item}><FileText size={17} />{item}{selectedMeetingTypes(meeting).length > 1 && !item.startsWith('03') && <small> × {selectedMeetingTypes(meeting).length} 个会议</small>}<CheckCircle2 size={16} /></div>)}
          </div>
          {message && <div className={`message ${messageTone}`}>{message}</div>}
          {job && (
            <div className={`job-card ${job.status}`}>
              {['queued', 'running'].includes(job.status) && <LoaderCircle className="spin" />}
              {job.status === 'completed' && <CheckCircle2 />}
              {job.status === 'failed' && <FileArchive />}
              <div>
                <strong>{{ queued: '等待生成', running: '正在生成', completed: '文件包已生成', failed: '生成失败' }[job.status]}</strong>
                <span>{job.error || job.result?.output_dir || job.progress?.message || '正在准备文件'}</span>
                {job.status === 'completed' && job.result?.manifest?.word_qa_warning && (
                  <span className="job-warning">{job.result.manifest.word_qa_warning}</span>
                )}
              </div>
              {job.status === 'completed' && <div className="job-actions"><button className="secondary" onClick={openJobFolder}><FolderOpen size={17} />打开文件夹</button><button className="primary" onClick={exportJobZip}><Download size={17} />保存 ZIP</button></div>}
            </div>
          )}
          <div className="wizard-actions"><button className="secondary" onClick={returnToProposalEditing} disabled={busy === 'copy'}><ChevronLeft size={17} />{job?.status === 'completed' || meeting.status === 'generated' ? '复制并返回修改' : '返回修改'}</button><button className="primary" onClick={generate} disabled={!validation?.valid || busy === 'generate' || job?.status === 'running'}><FileArchive size={17} />生成全套文件</button></div>
        </section>
      )}
    </div>
  )
}

function HistoryPanel({ meetings, jobs, onResume, onRefresh }: { meetings: Meeting[]; jobs: GenerationJob[]; onResume: (meeting: Meeting) => void; onRefresh: () => Promise<void> }) {
  const [message, setMessage] = useState('')
  const [busyMeetingId, setBusyMeetingId] = useState<number | null>(null)
  const [deleteTarget, setDeleteTarget] = useState<Meeting | null>(null)
  const openFolder = async (jobId: number) => {
    try {
      const result = await api<{ path: string }>(`/api/generation-jobs/${jobId}/open-folder`, mutation('POST'))
      setMessage(`已打开：${result.path}`)
    } catch (error) {
      setMessage((error as Error).message)
    }
  }
  const exportZip = async (jobId: number) => {
    try {
      const result = await api<{ path: string }>(`/api/generation-jobs/${jobId}/export-zip`, mutation('POST'))
      setMessage(result.path ? `ZIP 已保存到：${result.path}` : '已取消保存 ZIP。')
    } catch (error) {
      setMessage((error as Error).message)
    }
  }
  const resume = async (meeting: Meeting) => {
    if (!meeting.id) return
    if (meeting.status !== 'generated') {
      onResume(meeting)
      return
    }
    setBusyMeetingId(meeting.id)
    try {
      const copy = await api<Meeting>(`/api/meetings/${meeting.id}/copy-for-edit`, mutation('POST'))
      await onRefresh()
      onResume(copy)
    } catch (error) {
      setMessage((error as Error).message)
    } finally {
      setBusyMeetingId(null)
    }
  }
  const deleteMeeting = async () => {
    if (!deleteTarget?.id) return
    setBusyMeetingId(deleteTarget.id)
    try {
      await api(`/api/meetings/${deleteTarget.id}`, mutation('DELETE'))
      setDeleteTarget(null)
      setMessage('会议资料及其生成版本已删除。')
      await onRefresh()
    } catch (error) {
      setMessage((error as Error).message)
    } finally {
      setBusyMeetingId(null)
    }
  }
  return (
    <>
    <section className="panel history-panel">
      <div className="panel-heading"><div><p className="eyebrow">历史与版本</p><h2>会议资料</h2></div><StatusPill>{meetings.length} 个会议</StatusPill></div>
      {meetings.length === 0 && <div className="empty-state"><CalendarDays /><p>尚无会议草稿</p></div>}
      <div className="history-list">
        {meetings.map((meeting) => {
          const latest = jobs.find((job) => job.meeting_id === meeting.id)
          return <div key={meeting.id}><span className="history-date">{meeting.held_at?.slice(0, 10)}</span><div><strong>{meeting.company_snapshot?.short_name || meeting.company_snapshot?.full_name}</strong><p>{meetingName(meeting)} · {proposalCountSummary(meeting)}</p></div><StatusPill tone={meeting.status === 'generated' ? 'good' : 'neutral'}>{meeting.status === 'generated' ? '已生成快照' : '草稿'}</StatusPill><div className="history-actions"><button className="secondary compact" onClick={() => resume(meeting)} disabled={busyMeetingId === meeting.id}>{meeting.status === 'generated' ? '复制并编辑' : '继续编辑'}</button>{latest?.status === 'completed' && <><button className="icon-button" onClick={() => openFolder(latest.id)} title="打开生成文件夹"><FolderOpen size={17} /></button><button className="icon-button" onClick={() => exportZip(latest.id)} title="保存最近版本 ZIP"><Download size={17} /></button></>}<button className="icon-button danger" onClick={() => setDeleteTarget(meeting)} title="删除会议资料"><Trash2 size={17} /></button></div></div>
        })}
      </div>
      {message && <div className="message">{message}</div>}
    </section>
    {deleteTarget && (
      <ConfirmDialog
        title="删除这份会议资料？"
        cancelLabel="取消"
        confirmLabel="确认删除"
        onCancel={() => setDeleteTarget(null)}
        onConfirm={deleteMeeting}
      >
        <p><strong>{deleteTarget.company_snapshot?.short_name || deleteTarget.company_snapshot?.full_name}</strong> · {meetingName(deleteTarget)}</p>
        <small>会议草稿、生成记录、版本文件夹及 ZIP 将一并删除，此操作无法撤销。</small>
      </ConfirmDialog>
    )}
    </>
  )
}

function HostAssistantPanel({ meetings, onRefresh, onOpenSettings }: { meetings: Meeting[]; onRefresh: () => Promise<void>; onOpenSettings: () => void }) {
  const boardMeetings = meetings.filter((item) => (item.meeting_types ?? [item.meeting_type]).includes('board') && item.status !== 'generated' && item.id)
  const [meetingId, setMeetingId] = useState<number>(boardMeetings[0]?.id ?? 0)
  const meeting = boardMeetings.find((item) => item.id === meetingId)
  const boardProposals = meeting ? proposalsFor(meeting, 'board') : []
  const [attachments, setAttachments] = useState<HostAttachment[]>([])
  const [drafts, setDrafts] = useState<HostDraft[]>([])
  const [source, setSource] = useState('')
  const [preview, setPreview] = useState('')
  const [globalInstruction, setGlobalInstruction] = useState('')
  const [itemInstruction, setItemInstruction] = useState('')
  const [targetLength, setTargetLength] = useState('标准')
  const [customLength, setCustomLength] = useState(300)
  const [uploadProposalKey, setUploadProposalKey] = useState('')
  const [message, setMessage] = useState('')
  const [busy, setBusy] = useState(false)
  const [revision, setRevision] = useState<Record<number, string>>({})
  const [edits, setEdits] = useState<Record<number, { summary: string; host_text: string; uncertainties: string }>>({})
  const [aiReady, setAiReady] = useState<boolean | null>(null)

  const refreshAssistant = useCallback(async (id: number) => {
    if (!id) return
    const [attachmentRows, draftRows] = await Promise.all([
      api<HostAttachment[]>(`/api/meetings/${id}/host-assistant/attachments`),
      api<HostDraft[]>(`/api/meetings/${id}/host-assistant/drafts`),
    ])
    setAttachments(attachmentRows)
    setDrafts(draftRows)
    setEdits(Object.fromEntries(draftRows.map((draft) => [draft.id, {
      summary: draft.summary,
      host_text: draft.host_text,
      uncertainties: draft.uncertainties.join('\n'),
    }])))
  }, [])

  useEffect(() => { if (meetingId) refreshAssistant(meetingId).catch((error) => setMessage((error as Error).message)) }, [meetingId, refreshAssistant])
  useEffect(() => {
    api<AISettings>('/api/settings/ai')
      .then((settings) => setAiReady(settings.has_api_key))
      .catch(() => setAiReady(false))
  }, [])
  useEffect(() => {
    if (!meeting || !source) return
    if (source.startsWith('proposal:')) {
      const key = source.slice(9)
      const proposal = boardProposals.find((item, index) => String(item.order || index + 1) === key)
      setPreview(proposal ? bodyJsonToPlainText(proposal.body_json) : '')
    } else if (source.startsWith('attachment:')) {
      const attachment = attachments.find((item) => item.id === Number(source.slice(11)))
      setPreview(attachment?.extracted_text ?? '')
    }
  }, [source, meeting, attachments])

  const uploadFiles = async (event: React.ChangeEvent<HTMLInputElement>) => {
    const files = Array.from(event.target.files ?? [])
    if (!files.length || !meetingId) return
    if (files.length > 20) { setMessage('每次最多上传 20 份文件。'); return }
    setBusy(true)
    try {
      let proposalKey = uploadProposalKey
      if (!proposalKey && meeting) {
        const nextOrder = Math.max(0, ...boardProposals.map((item) => item.order)) + 1
        const firstName = files[0].name.replace(/\.(docx|pdf|txt)$/i, '')
        const proposal: Proposal = {
          order: nextOrder, title: firstName, body_json: { type: 'doc', content: [{ type: 'paragraph', content: [] }] },
          vote: { agree: 0, oppose: 0, abstain: 0, recuse: 0 }, recused_person_ids: [], recused_person_names: [],
          submit_to_shareholders: false, submit_to_board: false, reviews: [], decision_result: '通过', children: [],
        }
        const normalizedMeeting = normalizeMeetingVotes(meeting)
        await api(`/api/meetings/${meetingId}`, mutation('PUT', withProposalsFor(normalizedMeeting, 'board', [...proposalsFor(normalizedMeeting, 'board'), proposal])))
        proposalKey = String(nextOrder)
        await onRefresh()
      }
      const form = new FormData()
      files.forEach((file) => form.append('files', file))
      form.append('proposal_key', proposalKey)
      const rows = await api<HostAttachment[]>(`/api/meetings/${meetingId}/host-assistant/attachments`, { method: 'POST', body: form })
      await refreshAssistant(meetingId)
      if (rows[0]) setSource(`attachment:${rows[0].id}`)
      setMessage(`已安全提取 ${rows.length} 份文件；发送 AI 前可继续删改预览正文。`)
    } catch (error) { setMessage((error as Error).message) }
    finally { setBusy(false); event.target.value = '' }
  }

  const generate = async (consent = false) => {
    if (!meeting || !source || !preview.trim()) { setMessage('请先选择议案或上传文件，并确认预览正文。'); return }
    let proposalKey = ''
    let title = ''
    let sourceType = 'proposal'
    let attachmentId: number | undefined
    if (source.startsWith('proposal:')) {
      proposalKey = source.slice(9)
      title = boardProposals.find((item) => String(item.order) === proposalKey)?.title ?? ''
    } else {
      sourceType = 'attachment'
      attachmentId = Number(source.slice(11))
      const attachment = attachments.find((item) => item.id === attachmentId)
      proposalKey = attachment?.proposal_key || String(boardProposals.length + 1)
      title = attachment?.filename.replace(/\.(docx|pdf|txt)$/i, '') ?? ''
    }
    if (!consent) {
      try {
        const settings = await api<AISettings>('/api/settings/ai')
        if (!settings.has_api_key) { setMessage('请先在“设置 → AI 接口设置”中填写并测试 API Key。'); return }
        if (settings.consent_required) {
          const confirmed = window.confirm(
            `即将把材料发送到：\n提供商：${settings.provider_name}\n接口：${settings.base_url}\n模型：${settings.model}\n文件/议案：${title}\n预计发送：${preview.length} 字\n\n是否继续？`
          )
          if (!confirmed) return
          consent = true
        }
      } catch (error) { setMessage((error as Error).message); return }
    }
    setBusy(true)
    try {
      const job = await api<HostJob>(`/api/meetings/${meetingId}/host-assistant/generate`, mutation('POST', {
        global_instruction: globalInstruction, consent,
        items: [{ proposal_key: proposalKey, title, source_type: sourceType, attachment_id: attachmentId, preview_text: preview, instruction: itemInstruction, target_length: targetLength === '自定义' ? `${customLength}字` : targetLength }],
      }))
      setMessage('已提交生成任务，可保留现有版本；正在等待该议案完成。')
      for (let count = 0; count < 240; count += 1) {
        await new Promise((resolve) => window.setTimeout(resolve, 500))
        const state = await api<HostJob>(`/api/host-assistant/jobs/${job.id}`)
        if (state.status === 'completed' || state.status === 'failed') {
          await refreshAssistant(meetingId)
          const failed = state.items.filter((item) => item.status === 'failed')
          setMessage(failed.length ? `生成结束：${failed.map((item) => item.error).join('；')}` : '内容精华和主持人口播稿已生成，请编辑并确认采用。')
          return
        }
      }
      setMessage('任务仍在后台运行，可稍后重新进入本页查看。')
    } catch (error) { setMessage((error as Error).message) }
    finally { setBusy(false) }
  }

  const saveDraft = async (draft: HostDraft) => {
    const edit = edits[draft.id]
    if (!edit) return
    try {
      await api(`/api/host-assistant/drafts/${draft.id}`, mutation('PUT', {
        summary: edit.summary, host_text: edit.host_text,
        uncertainties: edit.uncertainties.split('\n').map((item) => item.trim()).filter(Boolean),
        source_chunk_ids: draft.source_chunk_ids,
      }))
      await refreshAssistant(meetingId); setMessage('手工修改已保存为新版本，原版本仍可回退。')
    } catch (error) { setMessage((error as Error).message) }
  }
  const reviseDraft = async (draft: HostDraft) => {
    if (!revision[draft.id]?.trim()) return
    setBusy(true)
    try {
      await api(`/api/host-assistant/drafts/${draft.id}/revise`, mutation('POST', { instruction: revision[draft.id] }))
      await refreshAssistant(meetingId); setMessage('已按要求生成新版本，未覆盖原稿。')
    } catch (error) { setMessage((error as Error).message) }
    finally { setBusy(false) }
  }
  const selectDraft = async (draft: HostDraft) => {
    try { await api(`/api/host-assistant/drafts/${draft.id}/select`, mutation('POST')); await refreshAssistant(meetingId); setMessage(`已确认采用议案 ${draft.proposal_key} 的 v${draft.version}。`) }
    catch (error) { setMessage((error as Error).message) }
  }
  const exportWord = async () => {
    try { const result = await api<{ path: string }>(`/api/meetings/${meetingId}/host-assistant/export`, mutation('POST')); setMessage(`主持词 Word 已导出：${result.path}`) }
    catch (error) { setMessage((error as Error).message) }
  }

  const aiPrerequisite = <div className={`ai-prerequisite-banner ${aiReady ? 'ready' : 'required'}`}><Bot size={24} /><div><strong>本功能由 AI 驱动，开始填写前请先配置 API Key</strong><span>{aiReady ? '已检测到本机 API Key，可以继续准备议案材料。' : '未配置 Key 时无法生成。请先进入设置填写并测试接口，避免材料填写完成后才发现无法使用。'}</span></div><button className={aiReady ? 'secondary' : 'primary'} onClick={onOpenSettings}><Settings size={16} />{aiReady ? '查看 AI 设置' : '现在填写 API Key'}</button></div>

  if (!boardMeetings.length) return <section className="panel host-assistant-page">{aiPrerequisite}<p className="eyebrow">主持词助手</p><h2>请先创建董事会草稿</h2><p className="lead">第一版仅处理董事会主持词。保存会议和议案后即可在这里导入材料并生成。</p></section>
  return (
    <section className="panel host-assistant-page">
      {aiPrerequisite}
      <div className="panel-heading"><div><p className="eyebrow"><Bot size={15} />受控 AI 工作区</p><h2>主持词助手</h2><p className="lead">AI 只总结议案与润色口播；会议时间、人员、回避与表决结果仍以本地会议数据为准。</p></div><button className="primary" onClick={exportWord} disabled={!meetingId}><FileText size={17} />导出已确认主持词</button></div>
      <div className="assistant-grid">
        <div className="assistant-source-card">
          <h3>1. 选择会议与材料</h3>
          <label className="field"><span>董事会草稿</span><select value={meetingId} onChange={(event) => { setMeetingId(Number(event.target.value)); setSource('') }}>{boardMeetings.map((item) => <option key={item.id} value={item.id}>{item.company_snapshot.short_name || item.company_snapshot.full_name} · {item.board_term}董事会{item.meeting_number}会议</option>)}</select></label>
          <label className="field"><span>已有议案或上传材料</span><select value={source} onChange={(event) => setSource(event.target.value)}><option value="">请选择</option>{boardProposals.map((item) => <option key={`p-${item.order}`} value={`proposal:${item.order}`}>议案 {item.order}：{item.title}</option>)}{attachments.map((item) => <option key={`a-${item.id}`} value={`attachment:${item.id}`}>附件：{item.filename}</option>)}</select></label>
          <label className="field"><span>上传时关联到议案（留空则新建议案）</span><select value={uploadProposalKey} onChange={(event) => setUploadProposalKey(event.target.value)}><option value="">新建议案</option>{boardProposals.map((item) => <option key={item.order} value={item.order}>议案 {item.order}：{item.title}</option>)}</select></label>
          <label className="secondary upload-button"><Upload size={17} />上传 DOCX / 文字型 PDF / TXT<input type="file" multiple accept=".docx,.pdf,.txt" onChange={uploadFiles} disabled={busy} /></label>
          <small>单文件不超过 25MB，每次最多 20 份；扫描型 PDF 请先 OCR。</small>
        </div>
        <div className="assistant-source-card">
          <h3>2. 检查发送内容</h3>
          <label className="field"><span>正文预览（发送前可删改）</span><textarea className="assistant-preview" value={preview} onChange={(event) => setPreview(event.target.value)} placeholder="选择议案或上传材料后显示提取正文" /></label>
          <div className="form-grid"><label className="field"><span>目标长度</span><select value={targetLength} onChange={(event) => setTargetLength(event.target.value)}><option>简短</option><option>标准</option><option>详细</option><option>自定义</option></select>{targetLength === '自定义' && <input type="number" min="50" max="5000" value={customLength} onChange={(event) => setCustomLength(Number(event.target.value))} aria-label="自定义字数" />}</label><label className="field"><span>单项要求</span><input value={itemInstruction} onChange={(event) => setItemInstruction(event.target.value)} placeholder="如：强调财务影响" /></label><label className="field wide"><span>整体要求</span><input value={globalInstruction} onChange={(event) => setGlobalInstruction(event.target.value)} placeholder="如：使用董事长口吻，避免书面化长句" /></label></div>
          <button className="primary" onClick={() => generate()} disabled={busy || !preview.trim()}>{busy ? <LoaderCircle className="spin" /> : <Send size={17} />}生成当前议案</button>
        </div>
      </div>
      {message && <div className="message">{message}</div>}
      <div className="assistant-drafts"><h3>3. 编辑、修订与确认版本</h3>{!drafts.length && <p className="lead">尚无 AI 草稿。每次生成、手工保存或对话修订都会保留为独立版本。</p>}{drafts.map((draft) => {
        const edit = edits[draft.id] ?? { summary: draft.summary, host_text: draft.host_text, uncertainties: draft.uncertainties.join('\n') }
        return <article key={draft.id} className={`assistant-draft-card ${draft.selected ? 'selected' : ''}`}><div className="panel-heading"><div><strong>议案 {draft.proposal_key} · {draft.title}</strong><small>v{draft.version} · 来源片段 {draft.source_chunk_ids.join('、') || '未标注'}</small></div>{draft.selected ? <StatusPill tone="good">已确认采用</StatusPill> : <button className="secondary" onClick={() => selectDraft(draft)}><CheckCircle2 size={16} />确认采用/回退到此版</button>}</div><label className="field"><span>内容精华</span><textarea value={edit.summary} onChange={(event) => setEdits((current) => ({ ...current, [draft.id]: { ...edit, summary: event.target.value } }))} /></label><label className="field"><span>主持人口播稿</span><textarea className="host-text-editor" value={edit.host_text} onChange={(event) => setEdits((current) => ({ ...current, [draft.id]: { ...edit, host_text: event.target.value } }))} /></label><label className="field"><span>不确定事项（每行一项）</span><textarea value={edit.uncertainties} onChange={(event) => setEdits((current) => ({ ...current, [draft.id]: { ...edit, uncertainties: event.target.value } }))} /></label><div className="assistant-actions"><button className="secondary" onClick={() => saveDraft(draft)}><Save size={16} />保存为新版本</button><input value={revision[draft.id] ?? ''} onChange={(event) => setRevision((current) => ({ ...current, [draft.id]: event.target.value }))} placeholder="对话修订：如压缩到 200 字" /><button className="secondary" onClick={() => reviseDraft(draft)} disabled={busy || !revision[draft.id]?.trim()}><RefreshCw size={16} />生成修订版</button></div></article>
      })}</div>
    </section>
  )
}

function SettingsPanel({ focusBackup = 0 }: { focusBackup?: number }) {
  const [health, setHealth] = useState<Record<string, any> | null>(null)
  const [outputPath, setOutputPath] = useState('')
  const [target, setTarget] = useState('')
  const [message, setMessage] = useState('')
  const [aiSettings, setAiSettings] = useState<AISettings>({ provider_name: 'OpenAI compatible', base_url: 'https://api.openai.com/v1', model: 'gpt-4.1-mini', temperature: 0.2, timeout_seconds: 120, has_api_key: false, api_key_masked: '' })
  const [apiKey, setApiKey] = useState('')
  useEffect(() => {
    Promise.all([
      api<Record<string, any>>('/api/health'),
      api<{ path: string }>('/api/settings/output-directory'),
      api<AISettings>('/api/settings/ai'),
    ]).then(([healthResult, outputResult, aiResult]) => {
      setHealth(healthResult)
      setOutputPath(outputResult.path)
      setAiSettings(aiResult)
    })
  }, [])
  useEffect(() => {
    if (!focusBackup) return
    window.setTimeout(() => {
      document.getElementById('data-backup-section')?.focus()
    }, 80)
  }, [focusBackup])
  const chooseOutput = async () => {
    try {
      const result = await api<{ path: string }>('/api/settings/output-directory/select', mutation('POST'))
      if (result.path) setOutputPath(result.path)
    } catch (error) { setMessage((error as Error).message) }
  }
  const saveOutput = async () => {
    try {
      const result = await api<{ path: string }>('/api/settings/output-directory', mutation('PUT', { path: outputPath }))
      setOutputPath(result.path)
      setHealth((current) => current ? { ...current, output_root: result.path } : current)
      setMessage(`输出目录已保存：${result.path}`)
    } catch (error) { setMessage((error as Error).message) }
  }
  const openOutput = async () => {
    try {
      const result = await api<{ path: string }>('/api/settings/output-directory/open', mutation('POST'))
      setMessage(`已打开输出目录：${result.path}`)
    } catch (error) { setMessage((error as Error).message) }
  }
  const backup = async () => {
    try {
      const result = await api<{ path: string }>('/api/backups/export', mutation('POST', { target_path: target }))
      setMessage(`备份已保存：${result.path}`)
    } catch (error) { setMessage((error as Error).message) }
  }
  const restore = async () => {
    if (!target || !window.confirm('恢复备份会替换当前本机数据库。系统会先自动保存一份恢复前备份，是否继续？')) return
    try {
      const result = await api<{ path: string }>('/api/backups/import', mutation('POST', { target_path: target }))
      setMessage(`已从备份恢复：${result.path}。请重新启动应用。`)
    } catch (error) { setMessage((error as Error).message) }
  }
  const saveAI = async () => {
    try {
      const result = await api<AISettings>('/api/settings/ai', mutation('PUT', { ...aiSettings, api_key: apiKey }))
      setAiSettings(result); setApiKey(''); setMessage('AI 接口设置已加密保存在本机。')
    } catch (error) { setMessage((error as Error).message) }
  }
  const testAI = async () => {
    try {
      if (apiKey) await saveAI()
      const result = await api<{ message: string }>('/api/settings/ai/test', mutation('POST'))
      setMessage(result.message)
    } catch (error) { setMessage((error as Error).message) }
  }
  return (
    <section className="panel settings-page">
      <p className="eyebrow">本机环境</p><h2>设置与健康检查</h2>
      <div className="health-grid">
        <div><strong>参考模板</strong>{health?.template_errors?.length === 0 ? <StatusPill tone="good">哈希正常</StatusPill> : <StatusPill tone="bad">需要检查</StatusPill>}<small>{health?.template_dir}</small></div>
        <div><strong>Microsoft Word</strong>{health?.word_available ? <StatusPill tone="good">可用</StatusPill> : <StatusPill tone="bad">不可用</StatusPill>}<small>用于页码刷新和逐页 PDF 检查</small></div>
        <div><strong>本地数据库</strong><StatusPill tone="good">SQLite</StatusPill><small>{health?.data_dir}</small></div>
        <div><strong>输出目录</strong><StatusPill>版本化</StatusPill><small>{health?.output_root}</small></div>
      </div>
      <div className="ai-settings-box">
        <div className="panel-heading"><div><strong>AI 接口设置</strong><small>使用 OpenAI-compatible /chat/completions。API Key 仅接受写入，使用 Windows DPAPI 加密，不进入备份或日志。</small></div>{aiSettings.has_api_key && <StatusPill tone="good">已保存 {aiSettings.api_key_masked}</StatusPill>}</div>
        <div className="form-grid">
          <label className="field"><span>接口名称</span><input value={aiSettings.provider_name} onChange={(event) => setAiSettings({ ...aiSettings, provider_name: event.target.value })} placeholder="如 OpenAI / DeepSeek / 智谱" /></label>
          <label className="field"><span>模型名称</span><input value={aiSettings.model} onChange={(event) => setAiSettings({ ...aiSettings, model: event.target.value })} /></label>
          <label className="field wide"><span>OpenAI 兼容 Base URL</span><input value={aiSettings.base_url} onChange={(event) => setAiSettings({ ...aiSettings, base_url: event.target.value })} placeholder="https://api.example.com/v1" /></label>
          <label className="field wide"><span>API Key（留空保留现有值）</span><input type="password" value={apiKey} onChange={(event) => setApiKey(event.target.value)} autoComplete="new-password" /></label>
          <label className="field"><span>温度</span><input type="number" min="0" max="2" step="0.1" value={aiSettings.temperature} onChange={(event) => setAiSettings({ ...aiSettings, temperature: Number(event.target.value) })} /></label>
          <label className="field"><span>请求超时（秒）</span><input type="number" min="5" max="600" value={aiSettings.timeout_seconds} onChange={(event) => setAiSettings({ ...aiSettings, timeout_seconds: Number(event.target.value) })} /></label>
        </div>
        <div className="backup-actions"><button className="secondary" onClick={testAI}><RefreshCw size={17} />测试连接</button><button className="primary" onClick={saveAI}><Save size={17} />保存 AI 设置</button></div>
      </div>
      <div className="output-settings"><div><strong>会议文件输出目录</strong><small>新生成的公司／会议／版本文件夹和 ZIP 将保存到这里。</small></div><input value={outputPath} onChange={(e) => setOutputPath(e.target.value)} /><div className="backup-actions"><button className="secondary" onClick={chooseOutput}><FolderOpen size={17} />选择目录</button><button className="secondary" onClick={openOutput}><FolderOpen size={17} />打开</button><button className="primary" onClick={saveOutput} disabled={!outputPath.trim()}><Save size={17} />保存</button></div></div>
      <div className="backup-box" id="data-backup-section" tabIndex={-1}><div><strong>导出或恢复数据备份</strong><small>默认导出加密 ZIP，包含数据库、加密附件与 AI 草稿，不包含 API Key；仍支持导入旧 SQLite3。</small></div><input value={target} onChange={(e) => setTarget(e.target.value)} placeholder="D:\备份\公司治理文件助手-加密备份.zip" /><div className="backup-actions"><button className="secondary" onClick={backup} disabled={!target}><Download size={17} />导出</button><button className="secondary danger-text" onClick={restore} disabled={!target}><RefreshCw size={17} />恢复</button></div></div>
      {message && <div className="message">{message}</div>}
    </section>
  )
}

const lines = (value: string) => value.split(/[,，、\n]/).map((item) => item.trim()).filter(Boolean)

function shareholderPersonnel(people: Person[]) {
  const active = people.filter((person) => person.active !== false)
  const directors = active.filter((person) => person.categories.includes('director')).map((person) => person.name)
  const executives = active
    .filter((person) => person.categories.includes('executive') && !person.categories.includes('director') && !person.is_board_secretary)
    .map((person) => person.name)
  const secretary = active.find((person) => person.is_board_secretary)?.name
    ?? active.find((person) => person.categories.includes('secretary'))?.name
    ?? ''
  return { directors: [...new Set(directors)], executives: [...new Set(executives)], secretary }
}

function blankShareholderProject(company: Company): ShareholderMeeting {
  const people = company.people ?? []
  const personnel = shareholderPersonnel(people)
  const chair = people.find((person) => person.is_chairperson)?.name ?? ''
  const secretary = personnel.secretary
  return {
      company_id: company.id!, title: '新建股东会文件', source_exchange: 'unknown', parser_version: '2',
    source_snapshot: {}, overrides: [], acknowledged_warnings: [], change_reason: '用户核对修正',
    data: {
      company_full_name: company.full_name, company_short_name: company.short_name, stock_code: company.stock_code,
      meeting_name: '', meeting_date: '', meeting_time: '', venue: company.default_venue, mode: company.default_mode,
      convener: '董事会', host: chair, recorder: secretary, board_secretary: secretary,
      directors: personnel.directors, executives: personnel.executives, law_firm: '', lawyers: [], legal_opinion: '', has_rejected_proposals: null,
      attendance: { shareholder_count: 0, represented_shares: 0, total_share_ratio: 0, voting_share_ratio: 0, total_shares: 0, non_voting_shares: 0, voting_shares: 0 },
      proposals: [], listen_items: [], shareholder_questions: '经会议主持人询问，与会股东无异议。',
      counter_names: [], supervisor_names: [], source_placeholders: [],
    },
  }
}

function blankShareholderProposal(index: number): ShareholderProposal {
  return {
    number: String(index), title: '', kind: 'ordinary', result: '', vote: {}, minority_vote: {},
    special_resolution: false, recusal_required: false, recusal_names: [], recusal_entities: [], discussion: '',
  }
}

function ShareholderMeetingPanel({ companies }: { companies: Company[] }) {
  const [projects, setProjects] = useState<ShareholderMeeting[]>([])
  const [project, setProject] = useState<ShareholderMeeting | null>(null)
  const [companyId, setCompanyId] = useState<number>(companies[0]?.id ?? 0)
  const [versions, setVersions] = useState<ShareholderVersion[]>([])
  const [validation, setValidation] = useState<{ valid: boolean; errors: string[]; warnings: string[] } | null>(null)
  const [busy, setBusy] = useState('')
  const [message, setMessage] = useState('')
  const [previewOpen, setPreviewOpen] = useState(false)

  const loadProjects = useCallback(async () => {
    const rows = await api<ShareholderMeeting[]>('/api/shareholder-meetings')
    setProjects(rows)
  }, [])
  useEffect(() => { loadProjects().catch((error) => setMessage((error as Error).message)) }, [loadProjects])

  const openProject = async (id: number) => {
    setBusy('正在读取项目…')
    try {
      const [row, versionRows] = await Promise.all([
        api<ShareholderMeeting>(`/api/shareholder-meetings/${id}`),
        api<ShareholderVersion[]>(`/api/shareholder-meetings/${id}/versions`),
      ])
      setProject(row); setVersions(versionRows); setValidation(null); setMessage('')
    } catch (error) { setMessage((error as Error).message) } finally { setBusy('') }
  }

  const createProject = async () => {
    const company = companies.find((item) => item.id === companyId)
    if (!company?.id) return
    setBusy('正在创建项目…')
    try {
      const created = await api<ShareholderMeeting>('/api/shareholder-meetings', mutation('POST', blankShareholderProject(company)))
      await loadProjects(); await openProject(created.id!); setMessage('股东会项目已创建，请上传交易所公告。')
    } catch (error) { setMessage((error as Error).message) } finally { setBusy('') }
  }

  const save = async (): Promise<boolean> => {
    if (!project?.id) return false
    setBusy('正在保存草稿…')
    try {
      const saved = await api<ShareholderMeeting>(`/api/shareholder-meetings/${project.id}`, mutation('PUT', project))
      setProject(saved); await loadProjects(); setVersions(await api(`/api/shareholder-meetings/${project.id}/versions`));
      setMessage('草稿已保存，并已建立一个可恢复版本。')
      return true
    } catch (error) { setMessage((error as Error).message); return false } finally { setBusy('') }
  }

  const uploadSource = async (file?: File) => {
    if (!project?.id || !file) return
    const form = new FormData(); form.append('file', file)
    setBusy('正在解析交易所公告…')
    try {
      const result = await api<{ project: ShareholderMeeting }>(`/api/shareholder-meetings/${project.id}/source`, { method: 'POST', body: form })
      setProject(result.project); await loadProjects(); setVersions(await api(`/api/shareholder-meetings/${project.id}/versions`))
      setValidation(null); setMessage('公告已解析。请核对标红提示并补充内部信息。')
    } catch (error) { setMessage((error as Error).message) } finally { setBusy('') }
  }

  const runValidation = async () => {
    if (!project?.id) return
    setBusy('正在校验…')
    try {
      if (!await save()) return
      const result = await api<{ valid: boolean; errors: string[]; warnings: string[] }>(`/api/shareholder-meetings/${project.id}/validate`, mutation('POST'))
      setValidation(result); setMessage(result.valid ? '校验通过，可以生成文件。' : '仍有必填或表决数据错误。')
    } catch (error) { setMessage((error as Error).message) } finally { setBusy('') }
  }

  const generate = async () => {
    if (!project?.id) return
    setBusy('正在生成并调用 Word 检查排版…')
    try {
      if (!await save()) return
      const check = await api<{ valid: boolean; errors: string[]; warnings: string[] }>(`/api/shareholder-meetings/${project.id}/validate`, mutation('POST'))
      setValidation(check)
      if (!check.valid) {
        setMessage('请先处理下方“需要修改”中的必填项和表决问题。')
        return
      }
      const job = await api<ShareholderGenerationJob>(`/api/shareholder-meetings/${project.id}/generate`, mutation('POST'))
      let current = job
      for (let attempt = 0; attempt < 180 && ['queued', 'running'].includes(current.status); attempt += 1) {
        await new Promise((resolve) => window.setTimeout(resolve, 1000))
        current = await api<ShareholderGenerationJob>(`/api/shareholder-generation-jobs/${job.id}`)
        setBusy(current.progress?.message ?? '正在生成…')
      }
      if (current.status === 'failed') throw new Error(current.error || '生成失败')
      if (current.status !== 'completed') throw new Error('生成仍在进行，请稍后重新打开项目查看。')
      await openProject(project.id); setMessage('生成成功：决议、会议记录和 ZIP 均已就绪。')
    } catch (error) { setMessage((error as Error).message) } finally { setBusy('') }
  }

  const removeProject = async () => {
    if (!project?.id || !window.confirm('确定删除该股东会项目及加密源文件吗？')) return
    await api(`/api/shareholder-meetings/${project.id}`, mutation('DELETE'))
    setProject(null); setVersions([]); await loadProjects(); setMessage('项目已删除。')
  }

  const restore = async (version: number) => {
    if (!project?.id || !window.confirm(`恢复到版本 ${version}？当前内容会先自动备份。`)) return
    const restored = await api<ShareholderMeeting>(`/api/shareholder-meetings/${project.id}/versions/${version}/restore`, mutation('POST', { reason: `手工恢复版本${version}` }))
    setProject(restored); setVersions(await api(`/api/shareholder-meetings/${project.id}/versions`)); setMessage(`已恢复版本 ${version}。`)
  }

  const removeVersion = async (version: number) => {
    if (!project?.id || !window.confirm(`确定删除版本 ${version}？删除后无法恢复。`)) return
    setBusy(`正在删除版本 ${version}…`)
    try {
      await api(`/api/shareholder-meetings/${project.id}/versions/${version}`, mutation('DELETE'))
      setVersions(await api(`/api/shareholder-meetings/${project.id}/versions`))
      setMessage(`版本 ${version} 已删除。`)
    } catch (error) { setMessage((error as Error).message) } finally { setBusy('') }
  }

  const download = async (fileId: 'resolution' | 'minutes' | 'zip') => {
    if (!project?.id) return
    setBusy('请选择保存目录…')
    try {
      const result = await api<{ path: string }>(`/api/shareholder-meetings/${project.id}/export/${fileId}`, mutation('POST'))
      setMessage(result.path ? `文件已保存：${result.path}` : '已取消保存。')
    } catch (error) { setMessage((error as Error).message) } finally { setBusy('') }
  }

  const updateData = <K extends keyof ShareholderMeeting['data']>(key: K, value: ShareholderMeeting['data'][K]) => {
    if (project) setProject({ ...project, data: { ...project.data, [key]: value } })
  }
  const updateAttendance = (key: keyof ShareholderMeeting['data']['attendance'], value: number) => {
    if (project) updateData('attendance', { ...project.data.attendance, [key]: value })
  }
  const calculateAttendanceRatios = () => {
    if (!project) return
    const attendance = project.data.attendance
    updateData('attendance', {
      ...attendance,
      voting_shares: attendance.voting_shares || Math.max(0, attendance.total_shares - attendance.non_voting_shares),
      total_share_ratio: attendance.total_shares ? Number((attendance.represented_shares * 100 / attendance.total_shares).toFixed(4)) : attendance.total_share_ratio,
      voting_share_ratio: (attendance.voting_shares || attendance.total_shares - attendance.non_voting_shares) ? Number((attendance.represented_shares * 100 / (attendance.voting_shares || attendance.total_shares - attendance.non_voting_shares)).toFixed(4)) : attendance.voting_share_ratio,
    })
  }
  const applyShareholderPersonnel = (people: Person[], sourceLabel: string) => {
    const personnel = shareholderPersonnel(people)
    if (!personnel.directors.length && !personnel.executives.length && !personnel.secretary) {
      setMessage(`${sourceLabel}未找到可用的董秘、董事或高级管理人员，请继续手工填写。`)
      return
    }
    setProject((current) => current ? {
      ...current,
      data: {
        ...current.data,
        directors: personnel.directors,
        executives: personnel.executives,
        board_secretary: personnel.secretary || current.data.board_secretary,
      },
    } : current)
    setMessage(`${sourceLabel}已带入：${personnel.directors.length} 名董事、${personnel.executives.length} 名列席高管${personnel.secretary ? `，董秘为${personnel.secretary}` : ''}。均可继续手工修改。`)
  }
  const matchingShareholderCompany = () => companies.find((item) => item.stock_code && item.stock_code === project?.data.stock_code)
    ?? companies.find((item) => item.full_name && item.full_name === project?.data.company_full_name)
    ?? companies.find((item) => item.id === project?.company_id)
  const importCompanyPersonnel = () => {
    const company = matchingShareholderCompany()
    applyShareholderPersonnel(company?.people ?? [], '公司与人员档案')
  }
  const searchShareholderPersonnel = async () => {
    if (!project?.id) return
    const company = matchingShareholderCompany()
    if (!company?.id || !project.data.stock_code.trim()) {
      setMessage('请先确认证券代码和关联公司，再进行联网检索。')
      return
    }
    setBusy('正在联网检索董秘、董事和高级管理人员…')
    try {
      const result = await api<{ people?: Person[] }>(
        `/api/companies/${company.id}/personnel-preview`,
        mutation('POST', { stock_code: project.data.stock_code, exchange: company.exchange }),
      )
      applyShareholderPersonnel(result.people ?? [], '联网检索结果')
    } catch (error) { setMessage((error as Error).message) } finally { setBusy('') }
  }
  const updateProposal = (index: number, change: Partial<ShareholderProposal>) => {
    if (!project) return
    updateData('proposals', project.data.proposals.map((item, itemIndex) => itemIndex === index ? { ...item, ...change } : item))
  }
  const updateVote = (index: number, group: 'vote' | 'minority_vote', key: string, value: number) => {
    const proposal = project?.data.proposals[index]
    if (!proposal) return
    updateProposal(index, { [group]: { ...proposal[group], [key]: value } })
  }

  if (!project) {
    return (
      <section className="shareholder-page">
        <div className="section-heading"><div><p className="eyebrow">股东会文件</p><h2>股东会决议与会议记录</h2><small>上传交易所公告，生成可签署的决议和会议记录。</small></div></div>
        <div className="shareholder-create card-block">
          <label>选择公司<select value={companyId} onChange={(event) => setCompanyId(Number(event.target.value))}>{companies.map((company) => <option key={company.id} value={company.id}>{company.full_name}</option>)}</select></label>
          <button className="primary" onClick={createProject} disabled={!companyId || !!busy}><Plus size={17} />新建股东会项目</button>
        </div>
        <div className="shareholder-project-grid">
          {projects.map((item) => <button className="shareholder-project-card" key={item.id} onClick={() => openProject(item.id!)}><Landmark /><span><strong>{item.title || '未命名股东会'}</strong><small>{item.data?.company_full_name} · {{ sse: '上交所', szse: '深交所', bse: '北交所', unknown: '待识别' }[item.source_exchange]}</small></span><ArrowRight /></button>)}
          {!projects.length && <div className="empty-state">尚无股东会项目。</div>}
        </div>
        {(busy || message) && <div className="message">{busy || message}</div>}
      </section>
    )
  }

  const data = project.data
  const warnings = project.source_snapshot?.warnings ?? []
  return (
    <section className="shareholder-page">
      <div className="section-heading"><button className="secondary" onClick={() => setProject(null)}><ChevronLeft size={17} />项目列表</button><div><p className="eyebrow">股东会文件</p><h2>{project.title}</h2><small>{data.company_full_name} · {{ sse: '上交所', szse: '深交所', bse: '北交所', unknown: '待识别' }[project.source_exchange]}</small></div><button className="secondary danger-text" onClick={removeProject}><Trash2 size={17} />删除</button></div>

      <div className="shareholder-toolbar card-block">
        <label className="upload-button"><Upload size={17} />上传公告决议<input type="file" accept=".doc,.docx" onChange={(event) => uploadSource(event.target.files?.[0])} /></label>
        <button className="secondary" onClick={save}><Save size={17} />保存草稿</button>
        <button className="secondary" onClick={runValidation}><CheckCircle2 size={17} />校验</button>
        <button className="primary" onClick={generate} disabled={!!busy}><FileArchive size={17} />生成决议和会议记录</button>
        <label className="change-reason">本次修改说明<input value={project.change_reason} onChange={(e) => setProject({ ...project, change_reason: e.target.value })} /></label>
      </div>

      {warnings.length > 0 && <div className="issue-panel"><h3><AlertCircle size={18} />公告识别提示</h3>{warnings.map((warning) => <label key={warning.id}><input type="checkbox" checked={project.acknowledged_warnings.includes(warning.id)} onChange={(event) => setProject({ ...project, acknowledged_warnings: event.target.checked ? [...project.acknowledged_warnings, warning.id] : project.acknowledged_warnings.filter((id) => id !== warning.id) })} /><span>{warning.message}</span></label>)}</div>}
      {project.source_snapshot?.preview_text && <div className="card-block"><button className="collapse-button" onClick={() => setPreviewOpen(!previewOpen)}><FileText size={17} />公告正文预览{previewOpen ? <ChevronUp /> : <ChevronDown />}</button>{previewOpen && <textarea className="source-preview" value={project.source_snapshot.preview_text} readOnly />}</div>}

      <div className="card-block"><h3>会议基本信息</h3><div className="form-grid three-cols">
        <label>公司全称<input value={data.company_full_name} onChange={(e) => updateData('company_full_name', e.target.value)} /></label>
        <label>公司简称<input value={data.company_short_name} onChange={(e) => updateData('company_short_name', e.target.value)} /></label>
        <label>证券代码<input value={data.stock_code} onChange={(e) => updateData('stock_code', e.target.value)} /></label>
        <label>会议名称<input value={data.meeting_name} onChange={(e) => { updateData('meeting_name', e.target.value); setProject((current) => current ? { ...current, title: e.target.value || current.title } : current) }} /></label>
        <label>会议日期<input type="date" value={data.meeting_date} onChange={(e) => updateData('meeting_date', e.target.value)} /></label>
        <label>准确时间<input type="time" step="60" value={data.meeting_time} onChange={(e) => updateData('meeting_time', e.target.value)} /></label>
        <label className="span-2">会议地点<input value={data.venue} onChange={(e) => updateData('venue', e.target.value)} /></label>
        <label>召开方式<input value={data.mode} onChange={(e) => updateData('mode', e.target.value)} /></label>
        <label>召集人<input value={data.convener} onChange={(e) => updateData('convener', e.target.value)} /></label>
        <label>主持人<input value={data.host} onChange={(e) => updateData('host', e.target.value)} /></label>
        <label>会议记录人<input value={data.recorder} onChange={(e) => updateData('recorder', e.target.value)} /></label>
      </div></div>

      <div className="card-block"><div className="card-title-row"><div><h3>出席及股份信息</h3><small>人员可从公司档案或联网披露信息带入，带入后仍可自定义修改。</small></div><div className="personnel-import-actions"><button className="secondary" onClick={importCompanyPersonnel}><Users size={16} />从公司档案带入</button><button className="secondary" onClick={searchShareholderPersonnel} disabled={!!busy}><Search size={16} />一键联网检索人员</button><button className="secondary" onClick={calculateAttendanceRatios}>按股份数计算比例</button></div></div><div className="form-grid three-cols">
        {([['shareholder_count', '出席股东/代理人人数'], ['represented_shares', '代表股份数'], ['total_share_ratio', '占总股本比例(%)'], ['voting_share_ratio', '占有表决权股份比例(%)'], ['total_shares', '公司总股本'], ['non_voting_shares', '无表决权股份'], ['voting_shares', '有表决权股份总数']] as const).map(([key, label]) => <label key={key}>{label}<input type="number" step={key.includes('ratio') ? '0.0001' : '1'} value={data.attendance[key]} onChange={(e) => updateAttendance(key, Number(e.target.value))} /></label>)}
        <label className="span-2">出席董事（每行一人）<textarea value={data.directors.join('\n')} onChange={(e) => updateData('directors', lines(e.target.value))} /></label>
        <label>董事会秘书<input value={data.board_secretary} onChange={(e) => updateData('board_secretary', e.target.value)} /></label>
        <label className="span-2">列席高级管理人员<textarea value={data.executives.join('\n')} onChange={(e) => updateData('executives', lines(e.target.value))} /></label>
        <label>是否存在被否决议案<select value={data.has_rejected_proposals === null ? '' : String(data.has_rejected_proposals)} onChange={(e) => updateData('has_rejected_proposals', e.target.value === '' ? null : e.target.value === 'true')}><option value="">请选择</option><option value="false">无</option><option value="true">有</option></select></label>
      </div></div>

      <div className="card-block"><div className="card-title-row"><h3>议案及表决结果</h3><div className="download-row"><button className="secondary" onClick={() => updateData('proposals', data.proposals.map((item) => item.result ? item : { ...item, result: '通过' }))}><CheckCircle2 size={16} />未确认项设为通过</button><button className="secondary" onClick={() => updateData('proposals', [...data.proposals, blankShareholderProposal(data.proposals.length + 1)])}><Plus size={16} />添加议案</button></div></div>
        <div className="shareholder-proposals">{data.proposals.map((proposal, index) => <details className="proposal-editor" key={`${proposal.number}-${index}`} open={index === 0}><summary><strong>{proposal.number || index + 1}、{proposal.title || '未命名议案'}</strong><span>{proposal.result || '待确认'}</span></summary><div className="form-grid three-cols">
          <label>序号<input value={proposal.number} onChange={(e) => updateProposal(index, { number: e.target.value })} /></label><label className="span-2">议案名称<input value={proposal.title} onChange={(e) => updateProposal(index, { title: e.target.value })} /></label>
          <label>类型<select value={proposal.kind} onChange={(e) => updateProposal(index, { kind: e.target.value as ShareholderProposal['kind'] })}><option value="ordinary">普通/非累积投票</option><option value="cumulative">累积投票</option></select></label><label>审议结果<input placeholder="通过/不通过/当选" value={proposal.result} onChange={(e) => updateProposal(index, { result: e.target.value })} /></label><label><span>特别决议</span><input type="checkbox" checked={proposal.special_resolution} onChange={(e) => updateProposal(index, { special_resolution: e.target.checked })} /></label>
          {proposal.kind === 'ordinary' && <><label>有效表决权数<input type="number" value={proposal.eligible_shares ?? 0} onChange={(e) => updateProposal(index, { eligible_shares: Number(e.target.value) })} /></label>{(['agree', 'oppose', 'abstain'] as const).map((key) => <label key={key}>{({ agree: '同意', oppose: '反对', abstain: '弃权' } as const)[key]}票数<input type="number" value={proposal.vote[key] ?? 0} onChange={(e) => updateVote(index, 'vote', key, Number(e.target.value))} /></label>)}{(['agree_ratio', 'oppose_ratio', 'abstain_ratio'] as const).map((key) => <label key={key}>{({ agree_ratio: '同意比例%', oppose_ratio: '反对比例%', abstain_ratio: '弃权比例%' } as const)[key]}<input type="number" step="0.0001" value={proposal.vote[key] ?? 0} onChange={(e) => updateVote(index, 'vote', key, Number(e.target.value))} /></label>)}</>}
          {proposal.kind === 'cumulative' && <><label>得票数<input type="number" value={proposal.elected_votes ?? 0} onChange={(e) => updateProposal(index, { elected_votes: Number(e.target.value) })} /></label><label>得票比例(%)<input type="number" step="0.0001" value={proposal.elected_ratio ?? 0} onChange={(e) => updateProposal(index, { elected_ratio: Number(e.target.value) })} /></label></>}
          <label>需要回避表决<input type="checkbox" checked={proposal.recusal_required} onChange={(e) => updateProposal(index, { recusal_required: e.target.checked })} /></label><label>回避人员<input value={proposal.recusal_names.join('、')} onChange={(e) => updateProposal(index, { recusal_names: lines(e.target.value) })} /></label><label>关联股东/主体<input value={proposal.recusal_entities.join('、')} onChange={(e) => updateProposal(index, { recusal_entities: lines(e.target.value) })} /></label>
          {proposal.kind === 'ordinary' && <details className="minority-editor span-3"><summary>中小投资者单独计票（如适用）</summary><div className="form-grid three-cols">{(['agree', 'oppose', 'abstain', 'agree_ratio', 'oppose_ratio', 'abstain_ratio'] as const).map((key) => <label key={key}>{({ agree: '同意票数', oppose: '反对票数', abstain: '弃权票数', agree_ratio: '同意比例%', oppose_ratio: '反对比例%', abstain_ratio: '弃权比例%' } as const)[key]}<input type="number" step={key.includes('ratio') ? '0.0001' : '1'} value={proposal.minority_vote[key] ?? 0} onChange={(e) => updateVote(index, 'minority_vote', key, Number(e.target.value))} /></label>)}</div></details>}
          <label className="span-3">审议过程或讨论摘要<textarea value={proposal.discussion} onChange={(e) => updateProposal(index, { discussion: e.target.value })} /></label>
          <button className="secondary danger-text" onClick={() => updateData('proposals', data.proposals.filter((_, itemIndex) => itemIndex !== index))}><Trash2 size={15} />删除本议案</button>
        </div></details>)}</div>
        <label>不表决的“听取”事项（每行一项）<textarea value={data.listen_items.join('\n')} onChange={(e) => updateData('listen_items', lines(e.target.value))} /></label>
      </div>

      <div className="card-block"><h3>律师、记录与签署信息</h3><div className="form-grid three-cols">
        <label>律师事务所<input value={data.law_firm} onChange={(e) => updateData('law_firm', e.target.value)} /></label><label>见证律师<input value={data.lawyers.join('、')} onChange={(e) => updateData('lawyers', lines(e.target.value))} /></label><label>计票人<input value={data.counter_names.join('、')} onChange={(e) => updateData('counter_names', lines(e.target.value))} /></label>
        <label>监票人<input value={data.supervisor_names.join('、')} onChange={(e) => updateData('supervisor_names', lines(e.target.value))} /></label><label className="span-2">股东质询与答复<textarea value={data.shareholder_questions} onChange={(e) => updateData('shareholder_questions', e.target.value)} /></label>
        <label className="span-3">律师见证结论意见<textarea value={data.legal_opinion} onChange={(e) => updateData('legal_opinion', e.target.value)} /></label>
      </div></div>

      {validation && <div className={validation.valid ? 'success-panel' : 'issue-panel'}><h3>{validation.valid ? <CheckCircle2 /> : <AlertCircle />}{validation.valid ? '校验通过' : '需要修改'}</h3>{validation.errors.map((item) => <p key={item}>{item}</p>)}{validation.warnings.map((item) => <p key={item}>提示：{item}</p>)}</div>}
      {project.latest_result && <div className="success-panel"><h3><CheckCircle2 />{project.latest_result.version} 决议和会议记录已生成</h3><div className="download-row"><button className="secondary" onClick={() => download('resolution')}><Download size={16} />决议 Word</button><button className="secondary" onClick={() => download('minutes')}><Download size={16} />会议记录 Word</button><button className="primary" onClick={() => download('zip')}><FileArchive size={16} />下载 ZIP</button></div></div>}
      {versions.length > 0 && <div className="card-block"><h3>版本记录</h3><div className="version-list">{versions.map((item) => <div key={item.id}><span><strong>版本 {item.version}</strong><small>{item.reason} · {new Date(item.created_at).toLocaleString()}</small></span><div className="version-actions"><button className="secondary" onClick={() => restore(item.version)}>恢复</button><button className="secondary danger-text" onClick={() => removeVersion(item.version)}><Trash2 size={15} />删除</button></div></div>)}</div></div>}
      {(busy || message) && <div className="message sticky-message">{busy && <LoaderCircle className="spin" size={18} />}{busy || message}</div>}
    </section>
  )
}

function HomePanel({
  onNavigate,
  companyCount,
  meetingCount,
}: {
  onNavigate: (view: View) => void
  companyCount: number
  meetingCount: number
}) {
  const entries: Array<{
    view: View
    title: string
    description: string
    meta: string
    icon: React.ReactNode
  }> = [
    {
      view: 'companies',
      title: '公司与人员',
      description: '维护公司档案、董事名单与会议默认值。',
      meta: `${companyCount} 家公司档案`,
      icon: <Building2 />,
    },
    {
      view: 'meeting',
      title: '创建会议',
      description: '填写会议信息、议案内容与逐位董事表决。',
      meta: '开始一次新的董事会或专门委员会会议',
      icon: <ClipboardList />,
    },
    {
      view: 'history',
      title: '会议资料',
      description: '继续编辑草稿，打开或下载已生成文件。',
      meta: meetingCount ? `${meetingCount} 条会议记录` : '尚无会议记录',
      icon: <CalendarDays />,
    },
    {
      view: 'settings',
      title: '设置',
      description: '设置输出目录，并管理本地数据备份。',
      meta: '数据仅保存在本机',
      icon: <Settings />,
    },
  ]

  return (
    <section className="home-page restored-home">
      <div className="home-hero">
        <div className="home-hero-copy">
          <p className="eyebrow"><FileText size={14} />公司治理会议文件助手</p>
          <h2>公司治理文件助手</h2>
          <p>从公司档案到会议资料，在一个本地工作区中完成维护、编辑、检查和生成。</p>
          <div className="home-hero-actions">
            <button className="secondary" onClick={() => onNavigate('meeting')}>创建新会议<ArrowRight size={17} /></button>
            <button className="secondary" onClick={() => onNavigate('companies')}>维护公司档案</button>
          </div>
        </div>
        <div className="home-overview" aria-label="工作区概览">
          <img src={appIcon} alt="" aria-hidden="true" />
          <span>本地工作区</span>
          <strong>{companyCount}<small>家公司</small></strong>
          <strong>{meetingCount}<small>次会议</small></strong>
        </div>
      </div>

      <nav className="home-entry-grid" aria-label="工作阶段">
        {entries.map((entry, index) => (
          <button
            key={entry.view}
            className="home-entry-card"
            onClick={() => onNavigate(entry.view)}
          >
            <span className="home-entry-step">0{index + 1}</span>
            <span className="home-entry-icon">{entry.icon}</span>
            <span className="home-entry-copy">
              <strong>{entry.title}</strong>
              <small>{entry.description}</small>
              <em>{entry.meta}</em>
            </span>
            <ArrowRight className="home-entry-arrow" size={18} />
          </button>
        ))}
      </nav>

      <div className="home-status">
        <div><span className="privacy-dot" /><strong>本地安全模式</strong><small>数据库、备份和生成文件不会上传到网络。</small></div>
        <div><strong>推荐流程</strong><small>先确认公司档案，再创建会议并生成全套文件。</small></div>
      </div>
    </section>
  )
}

export default function App() {
  const [view, setView] = useState<View>('home')
  const [ready, setReady] = useState(false)
  const [fatal, setFatal] = useState('')
  const [companies, setCompanies] = useState<Company[]>([])
  const [meetings, setMeetings] = useState<Meeting[]>([])
  const [jobs, setJobs] = useState<GenerationJob[]>([])
  const [resumeMeeting, setResumeMeeting] = useState<Meeting | null>(null)
  const [helpOpen, setHelpOpen] = useState(false)
  const [settingsFocus, setSettingsFocus] = useState(0)

  const refresh = useCallback(async () => {
    const [companyRows, meetingRows, jobRows] = await Promise.all([
      api<Company[]>('/api/companies'),
      api<Meeting[]>('/api/meetings'),
      api<GenerationJob[]>('/api/generation-jobs'),
    ])
    setCompanies(companyRows)
    setMeetings(meetingRows)
    setJobs(jobRows)
  }, [])

  useEffect(() => {
    initializeSession().then(refresh).then(() => setReady(true)).catch((error) => setFatal((error as Error).message))
  }, [refresh])

  if (fatal) return <div className="fatal"><h1>应用启动失败</h1><p>{fatal}</p></div>
  if (!ready) return <div className="splash"><img className="splash-icon" src={appIcon} alt="" /><h1>公司治理文件助手</h1><LoaderCircle className="spin" /></div>

  const nav: Array<{ id: View; label: string; icon: React.ReactNode }> = [
    { id: 'home', label: '开始', icon: <Home /> },
    { id: 'companies', label: '公司与人员', icon: <Building2 /> },
    { id: 'meeting', label: '新建会议', icon: <ClipboardList /> },
    { id: 'hostAssistant', label: '主持词助手', icon: <Bot /> },
    { id: 'shareholders', label: '股东会文件', icon: <Landmark /> },
    { id: 'history', label: '会议资料', icon: <CalendarDays /> },
    { id: 'settings', label: '设置', icon: <Settings /> },
  ]
  const resumeFromHistory = (meeting: Meeting) => {
    setResumeMeeting(meeting)
    setView('meeting')
  }

  return (
    <div className={`app-shell ${view === 'home' ? 'home-mode' : ''}`}>
      <div className="app-menubar">
        <button className="menubar-brand" onClick={() => setView('home')}><img src={appIcon} alt="" /><strong>公司治理文件助手</strong></button>
        <div className="menu-items">
          <button onClick={() => setView('companies')}>公司</button>
          <button onClick={() => setView('meeting')}>会议</button>
          <button onClick={() => setView('history')}>文件</button>
          <button onClick={() => { setView('settings'); setSettingsFocus((value) => value + 1) }}>导出</button>
          <button onClick={() => setView('settings')}>设置</button>
          <button onClick={() => setHelpOpen(true)}>帮助</button>
        </div>
        <div className="menubar-status"><span className="privacy-dot" />本地模式</div>
      </div>
      <aside className="sidebar">
        <nav>{nav.map((item) => <button key={item.id} className={view === item.id ? 'active' : ''} onClick={() => setView(item.id)}>{item.icon}<span>{item.label}</span></button>)}</nav>
      </aside>
      <main>
        <header>
          <div className="window-controls">
            <Circle className="window-dot close" />
            <Circle className="window-dot minimize" />
            <Circle className="window-dot maximize" />
          </div>
          <div className="window-title"><h1>{{ home: '开始', companies: '公司与人员', meeting: '新建会议', hostAssistant: '主持词助手', shareholders: '股东会文件', history: '会议资料', settings: '设置' }[view]}</h1><p>严格沿用参考 Word 模板，生成可复用、可追溯的会议文件。</p></div>
          <span className="window-close">关闭</span>
        </header>
        <div className="page">
          {view === 'home' && <HomePanel onNavigate={setView} companyCount={companies.length} meetingCount={meetings.length} />}
          {view === 'companies' && <CompanyPanel companies={companies} refresh={refresh} />}
          <div hidden={view !== 'meeting'}><MeetingWizard companies={companies} onSaved={refresh} resumeMeeting={resumeMeeting} /></div>
          {view === 'hostAssistant' && <HostAssistantPanel meetings={meetings} onRefresh={refresh} onOpenSettings={() => setView('settings')} />}
          {view === 'shareholders' && <ShareholderMeetingPanel companies={companies} />}
          {view === 'history' && <HistoryPanel meetings={meetings} jobs={jobs} onResume={resumeFromHistory} onRefresh={refresh} />}
          {view === 'settings' && <SettingsPanel focusBackup={settingsFocus} />}
        </div>
      </main>
      {helpOpen && (
        <div className="modal-backdrop" role="presentation" onMouseDown={() => setHelpOpen(false)}>
          <div className="theme-modal help-dialog" role="dialog" aria-modal="true" aria-labelledby="help-dialog-title" onMouseDown={(event) => event.stopPropagation()}>
            <div className="modal-icon"><CircleHelp size={22} /></div>
            <div className="modal-copy">
              <h3 id="help-dialog-title">使用帮助</h3>
              <ol className="help-steps">
                <li><strong>维护公司与人员</strong><span>确认公司全称、董事名单、董秘和会议默认值。</span></li>
                <li><strong>创建会议</strong><span>填写基本信息、议案正文及每位董事的表决选择。</span></li>
                <li><strong>检查并生成</strong><span>通过校验后生成全套 Word 文件，并从会议资料中打开。</span></li>
              </ol>
            </div>
            <div className="modal-actions">
              <button className="secondary" type="button" onClick={() => setHelpOpen(false)}>关闭</button>
              <button className="primary" type="button" onClick={() => { setHelpOpen(false); setView('meeting') }}>开始创建会议</button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
