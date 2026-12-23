from __future__ import annotations

import asyncio
import re
from datetime import date, timedelta
from typing import Any

import httpx
import fitz


USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 Chrome/126.0 Safari/537.36"
)


class ProviderError(RuntimeError):
    pass


COMMITTEE_ALIASES = {
    "审计委员会": ("审计委员会",),
    "战略委员会": ("战略委员会", "战略与发展委员会"),
    "提名委员会": ("提名委员会",),
    "薪酬与考核委员会": ("薪酬与考核委员会", "薪酬委员会"),
    "独立董事专门会议": ("独立董事专门会议",),
}


def infer_committee_assignments(roles: list[str]) -> tuple[list[str], list[str]]:
    """Infer committee membership and conveners from disclosed role strings."""
    memberships: list[str] = []
    chairs: list[str] = []
    for role in roles:
        normalized = re.sub(r"\s+", "", role)
        for committee, aliases in COMMITTEE_ALIASES.items():
            if any(alias in normalized for alias in aliases):
                if committee not in memberships:
                    memberships.append(committee)
                if any(title in normalized for title in ("召集人", "主任委员", "主席")):
                    if committee not in chairs:
                        chairs.append(committee)
    # All disclosed independent directors are eligible participants in the
    # independent-director special meeting; users may adjust this in preview.
    if any("独立董事" in role and "非独立董事" not in role for role in roles):
        if "独立董事专门会议" not in memberships:
            memberships.append("独立董事专门会议")
    return memberships, chairs


def infer_director_kind(roles: list[str], is_director: bool) -> str:
    if any("独立董事" in role and "非独立董事" not in role for role in roles):
        return "independent"
    if is_director:
        return "non_independent"
    return ""


def parse_committee_disclosure(
    text: str, known_names: list[str]
) -> dict[str, dict[str, Any]]:
    """Parse committee members and conveners from an official election notice."""
    normalized = re.sub(r"\s+", "", text)
    result: dict[str, dict[str, Any]] = {}

    def names_in(fragment: str) -> list[str]:
        return sorted(
            (name for name in known_names if name in fragment),
            key=lambda name: fragment.index(name),
        )

    for committee, aliases in COMMITTEE_ALIASES.items():
        if committee == "独立董事专门会议":
            continue
        for alias in aliases:
            escaped = re.escape(alias)
            pattern = re.compile(
                rf"选举(?P<members>[^。；;]{{1,160}}?)担任[^。；;]{{0,100}}?{escaped}委员"
                rf"[，,](?:并)?由(?P<chair>[^。；;]{{1,40}}?)担任[^。；;]{{0,100}}?{escaped}召集人"
            )
            match = pattern.search(normalized)
            if match:
                members = names_in(match.group("members"))
                chairs = names_in(match.group("chair"))
            else:
                roster_match = None
                roster_patterns = (
                    rf"(?:\d+[、.])?{escaped}[：:](?P<roster>[^。；;]{{1,160}})[。；;]",
                    rf"(?:调整后)?(?:公司)?(?:董事会)?{escaped}(?:委员会)?"
                    rf"(?:成员|人员)(?:如下)?[：:](?P<roster>[^。；;]{{1,160}})[。；;]",
                )
                for roster_pattern in roster_patterns:
                    roster_match = re.search(roster_pattern, normalized)
                    if roster_match:
                        break
                if not roster_match:
                    continue
                roster = roster_match.group("roster")
                members = names_in(roster)
                chairs = [
                    name
                    for name in members
                    if re.search(
                        rf"{re.escape(name)}(?:先生|女士)?[（(][^）)]*"
                        rf"(?:主任委员|召集人|主席)[^）)]*[）)]",
                        roster,
                    )
                ]
            if members:
                result[committee] = {
                    "members": members,
                    "chair": chairs[0] if chairs else "",
                }
                break
    return result


async def _official_committee_assignments(
    announcements: list[dict[str, Any]], known_names: list[str]
) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    candidates = [
        item
        for item in announcements
        if item.get("url")
        and (
            item.get("committee_search")
            or any(
                keyword in item.get("title", "")
                for keyword in ("完成董事会换届", "专门委员会委员", "专门委员会成员")
            )
        )
    ]
    def candidate_key(item: dict[str, Any]) -> tuple[int, int]:
        priority = (
            0
            if any(
                word in item.get("title", "")
                for word in ("换届", "选举", "调整", "完成")
            )
            else 1
        )
        try:
            timestamp = int(item.get("date") or 0)
        except (TypeError, ValueError):
            timestamp = 0
        return priority, -timestamp

    candidates.sort(key=candidate_key)
    async with httpx.AsyncClient(timeout=25, headers={"User-Agent": USER_AGENT}) as client:
        for item in candidates[:12]:
            try:
                response = await client.get(item["url"], headers={"Referer": "https://www.cninfo.com.cn/"})
                response.raise_for_status()
                if len(response.content) > 15_000_000:
                    continue
                pdf = fitz.open(stream=response.content, filetype="pdf")
                text = "\n".join(page.get_text("text") for page in pdf)
                pdf.close()
                assignments = parse_committee_disclosure(text, known_names)
                if assignments:
                    return assignments, {
                        key: value for key, value in item.items() if key != "committee_search"
                    }
            except Exception:
                continue
    return {}, {}


def _exchange_prefix(code: str, exchange: str = "") -> str:
    normalized = exchange.lower()
    if normalized in {"sh", "sse", "上海"} or code.startswith(("5", "6", "9")):
        return "SH"
    return "SZ"


def _exchange_name(code: str, exchange: str = "") -> str:
    return "上海证券交易所" if _exchange_prefix(code, exchange) == "SH" else "深圳证券交易所"


async def search_companies(query: str) -> list[dict[str, Any]]:
    query = query.strip()
    if not query:
        return []
    url = "https://searchapi.eastmoney.com/api/suggest/get"
    params = {"input": query, "type": 14, "count": 15}
    async with httpx.AsyncClient(timeout=15, headers={"User-Agent": USER_AGENT}) as client:
        response = await client.get(url, params=params, headers={"Referer": "https://quote.eastmoney.com/"})
        response.raise_for_status()
        payload = response.json()
    rows = payload.get("QuotationCodeTable", {}).get("Data") or []
    result = []
    for row in rows:
        code = str(row.get("Code", ""))
        if not re.fullmatch(r"\d{6}", code):
            continue
        prefix = _exchange_prefix(code)
        result.append(
            {
                "stock_code": code,
                "short_name": row.get("Name", ""),
                "exchange": _exchange_name(code),
                "market_code": f"{prefix}{code}",
                "security_type": row.get("SecurityTypeName", ""),
                "source_kind": "公开财经数据（辅助定位）",
                "source_url": f"https://quote.eastmoney.com/{prefix.lower()}{code}.html",
            }
        )
    async def enrich_company_name(item: dict[str, Any]) -> dict[str, Any]:
        try:
            profile = await _company_profile(item["stock_code"], item["exchange"])
        except Exception:
            profile = {}
        return {
            **item,
            "full_name": profile.get("full_name", ""),
            "full_name_source_url": profile.get("source_url", ""),
        }

    # Never synthesize “简称+股份有限公司”. Use the disclosed company profile
    # name when available and otherwise leave the full name for manual entry.
    enriched = await asyncio.gather(*(enrich_company_name(item) for item in result[:8]))
    return list(enriched)


async def _cninfo_company(stock_code: str) -> dict[str, Any] | None:
    async with httpx.AsyncClient(timeout=15, headers={"User-Agent": USER_AGENT}) as client:
        response = await client.post(
            "https://www.cninfo.com.cn/new/information/topSearch/query",
            data={"keyWord": stock_code, "maxNum": "10"},
            headers={"Referer": "https://www.cninfo.com.cn/", "Accept": "application/json"},
        )
        response.raise_for_status()
        for item in response.json():
            if str(item.get("code")) == stock_code:
                return item
    return None


async def _official_announcements(
    stock_code: str,
    exchange: str,
    *,
    search_key: str = "董事会",
    page_size: int = 50,
) -> list[dict[str, Any]]:
    company = await _cninfo_company(stock_code)
    if not company:
        return []
    end = date.today()
    start = end - timedelta(days=365 * 4)
    is_sh = _exchange_prefix(stock_code, exchange) == "SH"
    form = {
        "pageNum": "1",
        "pageSize": str(page_size),
        "column": "sse" if is_sh else "szse",
        "tabName": "fulltext",
        "plate": "sh" if is_sh else "sz",
        "stock": f"{stock_code},{company.get('orgId', '')}",
        "searchkey": search_key,
        "secid": "",
        "category": "",
        "trade": "",
        "seDate": f"{start.isoformat()}~{end.isoformat()}",
        "sortName": "time",
        "sortType": "desc",
        "isHLtitle": "true",
    }
    async with httpx.AsyncClient(timeout=20, headers={"User-Agent": USER_AGENT}) as client:
        response = await client.post(
            "https://www.cninfo.com.cn/new/hisAnnouncement/query",
            data=form,
            headers={"Referer": "https://www.cninfo.com.cn/", "Accept": "application/json"},
        )
        response.raise_for_status()
        data = response.json()
    announcements = []
    for row in data.get("announcements") or []:
        title = re.sub(r"<[^>]+>", "", row.get("announcementTitle", ""))
        path = row.get("adjunctUrl", "")
        announcements.append(
            {
                "title": title,
                "date": str(row.get("announcementTime", "")),
                "url": f"https://static.cninfo.com.cn/{path.lstrip('/')}" if path else "",
                "source_kind": "巨潮资讯官方披露",
            }
        )
    return announcements


async def _company_profile(stock_code: str, exchange: str) -> dict[str, str]:
    code = f"{_exchange_prefix(stock_code, exchange)}{stock_code}"
    url = (
        "https://emweb.securities.eastmoney.com/"
        f"PC_HSF10/CompanySurvey/CompanySurveyAjax?code={code}"
    )
    async with httpx.AsyncClient(timeout=20, headers={"User-Agent": USER_AGENT}) as client:
        response = await client.get(
            url,
            headers={"Referer": "https://emweb.securities.eastmoney.com/"},
        )
        response.raise_for_status()
        row = response.json().get("jbzl") or {}
    return {
        "full_name": str(row.get("gsmc") or "").strip(),
        "contact_name": str(row.get("dm") or "").strip(),
        "contact_phone": str(row.get("lxdh") or "").strip(),
        "ir_email": str(row.get("dzxx") or "").strip(),
        "office_address": str(row.get("bgdz") or "").strip(),
        "source_url": url,
    }


def _infer_board_term(announcements: list[dict[str, Any]]) -> str:
    pattern = re.compile(r"(第[一二三四五六七八九十百零〇0-9]+届)董事会")
    for item in announcements:
        match = pattern.search(item.get("title", ""))
        if match:
            return match.group(1)
    return ""


async def preview_personnel(stock_code: str, exchange: str = "") -> dict[str, Any]:
    prefix = _exchange_prefix(stock_code, exchange)
    code = f"{prefix}{stock_code}"
    management_url = (
        "https://emweb.securities.eastmoney.com/"
        f"PC_HSF10/CompanyManagement/CompanyManagementAjax?code={code}"
    )
    async with httpx.AsyncClient(timeout=20, headers={"User-Agent": USER_AGENT}) as client:
        response = await client.get(
            management_url,
            headers={"Referer": "https://emweb.securities.eastmoney.com/"},
        )
        response.raise_for_status()
        management = response.json()
    official: list[dict[str, Any]] = []
    official_error = ""
    profile: dict[str, str] = {}
    profile_error = ""
    try:
        official = await _official_announcements(stock_code, exchange)
    except Exception as exc:  # official sites can rate-limit; preserve fallback result
        official_error = str(exc)
    try:
        profile = await _company_profile(stock_code, exchange)
    except Exception as exc:
        profile_error = str(exc)

    people = []
    seen: set[tuple[str, str]] = set()
    for row in management.get("RptManagerList") or []:
        name = str(row.get("xm", "")).strip()
        roles = [item.strip() for item in str(row.get("zw", "")).split(",") if item.strip()]
        if not name or not roles:
            continue
        categories: list[str] = []
        role_text = ",".join(roles)
        if any("董事" in role and "董事会秘书" not in role for role in roles):
            categories.append("director")
        if "监事" in role_text:
            categories.append("supervisor")
        if any(key in role_text for key in ("总经理", "总裁", "副总", "财务总监", "财务负责人")):
            categories.append("executive")
        if "董事会秘书" in role_text:
            categories.append("secretary")
        key = (name, role_text)
        if key in seen:
            continue
        seen.add(key)
        committee_memberships, committee_chairs = infer_committee_assignments(roles)
        is_director = "director" in categories
        people.append(
            {
                "name": name,
                "salutation": "女士" if row.get("xb") == "女" else "先生" if row.get("xb") == "男" else "",
                "roles": roles,
                "categories": categories,
                "active": "至今" in str(row.get("rzsj", "")) or not row.get("rzsj"),
                "sort_order": len(people) + 1,
                "is_chairperson": any("董事长" in role for role in roles),
                "is_board_secretary": any("董事会秘书" in role for role in roles),
                "committee_memberships": committee_memberships,
                "committee_chairs": committee_chairs,
                "director_kind": infer_director_kind(roles, is_director),
                "committee_source_url": "",
                "committee_source_title": "",
                "committee_source_date": "",
                "source_url": management_url,
                "source_date": date.today().isoformat(),
                "source_kind": "公开财经数据（待结合官方公告确认）",
                "confidence": "medium",
            }
        )
    committee_announcements: list[dict[str, Any]] = []
    try:
        supplemental = await asyncio.gather(
            _official_announcements(stock_code, exchange, search_key="专门委员会", page_size=30),
            _official_announcements(stock_code, exchange, search_key="换届选举", page_size=30),
        )
        seen_urls: set[str] = set()
        for rows in supplemental:
            for item in rows:
                url = item.get("url", "")
                if not url or url in seen_urls:
                    continue
                seen_urls.add(url)
                committee_announcements.append({**item, "committee_search": True})
    except Exception:
        committee_announcements = []
    committee_assignments, committee_source = await _official_committee_assignments(
        committee_announcements + official, [person["name"] for person in people]
    )
    if committee_assignments:
        for committee, assignment in committee_assignments.items():
            for person in people:
                memberships = person["committee_memberships"]
                chairs = person["committee_chairs"]
                if committee in memberships:
                    memberships.remove(committee)
                if committee in chairs:
                    chairs.remove(committee)
                if person["name"] in assignment["members"]:
                    memberships.append(committee)
                    person["committee_source_url"] = committee_source.get("url", "")
                    person["committee_source_title"] = committee_source.get("title", "")
                    person["committee_source_date"] = str(committee_source.get("date", ""))
                if person["name"] == assignment["chair"]:
                    chairs.append(committee)
    return {
        "stock_code": stock_code,
        "exchange": _exchange_name(stock_code, exchange),
        "board_term": _infer_board_term(official),
        "company_profile": profile,
        "people": people,
        "official_announcements": official[:20],
        "official_error": official_error,
        "profile_error": profile_error,
        "sources": [
            {
                "title": "巨潮资讯公开披露检索",
                "url": "https://www.cninfo.com.cn/",
                "kind": "official",
            },
            {
                "title": "东方财富公司管理层结构化数据",
                "url": management_url,
                "kind": "fallback",
            },
            {
                "title": "公司概况及投资者关系联系方式",
                "url": profile.get("source_url", ""),
                "kind": "fallback",
            },
        ],
        "requires_confirmation": True,
        "committee_source": committee_source,
        "committee_assignments": committee_assignments,
    }
