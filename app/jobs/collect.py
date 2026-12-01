import argparse
from datetime import datetime, timezone
from html.parser import HTMLParser
import json
from pathlib import Path
import re
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

import httpx
from psycopg.rows import dict_row

from app.jobs.store import (
    JOB_FIELDS, _source_key, _timestamp, _validate_quote, _write_requirements, _write_source,
    import_snapshot,
)

CICC_BASE = "https://cicc.zhiye.com"
CICC_DETAIL_API = CICC_BASE + "/api/JobAd/GetJobAdInfo"
CICC_LIST_API = CICC_BASE + "/api/Jobad/GetJobAdPageList"
CICC_PORTAL_ID = "1bb97a43-1bb9-42c2-b5c6-19ddc82c0cb9"


class VisibleText(HTMLParser):
    """从静态页面提取正文供离线采集和原文刷新。"""

    def __init__(self):
        """初始化可见文本与被隐藏标签的记录。"""
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        """进入脚本、样式或不显示的页面模板。"""
        if tag in {"script", "style", "template"}:
            self.hidden += 1

    def handle_endtag(self, tag):
        """退出隐藏标签，以换行保留块级正文边界。"""
        if tag in {"script", "style", "template"} and self.hidden:
            self.hidden -= 1
        if not self.hidden and tag in {"p", "div", "li", "tr", "h1", "h2", "h3", "section"}:
            self.parts.append("\n")

    def handle_data(self, data):
        """收集可见字符并归一化 HTML 排版空白。"""
        if not self.hidden and data.strip():
            self.parts.append(" ".join(data.split()))


def _page_text(content):
    """保留普通文本或从 HTML 中取得可核对的可见内容。"""
    if "<" not in content or ">" not in content:
        return content
    parser = VisibleText()
    parser.feed(content)
    parser.close()
    return "\n".join(line.strip() for line in " ".join(parser.parts).splitlines() if line.strip())


def reviewed_status(*, site_active: bool | None, open_quote: str | None,
                    closed_quote: str | None) -> str:
    """根据当前公告原句判定开放状态，平台在架不构成依据。"""
    if open_quote and closed_quote:
        return "unknown"
    if closed_quote:
        return "closed"
    return "open" if open_quote else "unknown"


def _public_url(url):
    """校验采集来源或报名入口使用普通网页地址。"""
    split = urlsplit(url)
    if split.scheme not in {"http", "https"} or not split.hostname or split.username or split.password:
        raise ValueError("来源或报名入口须为 HTTP(S) 页面")
    return url


def _capture(page, fetch, *, kind, prefix, url, fetched_at):
    """记录由采集者提供的逐岗摘录，必要时读取对应页面。"""
    _public_url(url)
    recorded = page.get(f"{prefix}_record")
    text = page.get(f"{prefix}_text")
    if text is None and recorded is None:
        text = _page_text(fetch(url))
    if not text and recorded is None:
        raise ValueError("来源须有实际摘录或原始数据")
    return {
        "source_key": _source_key(kind, url, fetched_at),
        "source_kind": kind, "url": url, "raw_text": text, "raw_record": recorded,
        "fetched_at": fetched_at,
    }


def _manifest_job(page, fetch):
    """将逐岗清单转换为快照，并核验状态和条款原句。"""
    platform = _capture(page, fetch, kind="search_result", prefix="platform",
                        url=page["platform_url"], fetched_at=page["fetched_at"])
    job = {field: page[field] for field in JOB_FIELDS if field in page}
    job.update(source_job_id=page["site_job_id"], sources=[platform], requirements=[])
    if page.get("timezone"):
        job["deadline_timezone"] = page["timezone"]
    if detail := page.get("detail_check"):
        url = _public_url(page["platform_detail_url"])
        fetched_at = detail.get("checked_at") or page["fetched_at"]
        job["sources"].append({
            "source_key": _source_key("platform_detail", url, fetched_at),
            "source_kind": "platform_detail", "url": url, "fetched_at": fetched_at,
            "raw_record": detail, "raw_text": detail.get("visible_text") or detail.get("page_title"),
        })
    if not page.get("source_url"):
        job.pop("apply_url", None)
        return job
    original = _capture(page, fetch, kind="original_public_page", prefix="source",
                        url=page["source_url"], fetched_at=page.get("source_fetched_at") or page["fetched_at"])
    job["sources"].append(original)
    if job.get("apply_url"):
        _public_url(job["apply_url"])
        if job["apply_url"] == original["url"]:
            job.pop("apply_url")
    original["duties"] = page.get("duties", [])
    for pos, clause in enumerate(page.get("requirements", []), 1):
        job["requirements"].append({**clause, "source_key": original["source_key"], "clause_no": pos})
    opened, closed, upcoming = (page.get(field) for field in ("open_quote", "closed_quote", "upcoming_quote"))
    for quote in (opened, closed, upcoming):
        if quote:
            _validate_quote(quote, original["raw_text"])
    status = reviewed_status(site_active=page.get("site_active"), open_quote=opened, closed_quote=closed)
    if upcoming:
        status = "unknown" if (opened or closed) else "upcoming"
    checked_at = page.get("status_checked_at") or original["fetched_at"]
    if opened or closed or upcoming:
        original["raw_record"] = {
            **(original["raw_record"] or {}),
            "_reviewed_status_quotes": {"open": opened, "closed": closed, "upcoming": upcoming},
        }
    if status == "unknown":
        job.pop("apply_url", None)
    job.update(application_status=status, status_checked_at=checked_at,
               status_source_key=original["source_key"],
               status_quote=None if status == "unknown" else opened or closed or upcoming)
    if reviewed_at := page.get("requirements_reviewed_at"):
        if _timestamp(reviewed_at) < _timestamp(original["fetched_at"]):
            raise ValueError("资格审阅时间早于公告采集时间")
        job["requirements_reviewed_at"] = reviewed_at
    return job


def collect_pages(db, pages: list[dict], fetch) -> int:
    """导入具有实际页面来源的逐岗清单，返回去重数量。"""
    jobs = [_manifest_job(page, fetch) for page in pages]
    observed_at = max((_timestamp(page["fetched_at"]) for page in pages), default=None)
    unique = len({page["site_job_id"] for page in pages})
    origins = len({page["site_job_id"] for page in pages if page.get("source_url")})
    return import_snapshot(db, {
        "collected_on": observed_at.date().isoformat() if observed_at else None,
        "coverage": f"职点迷津公开列表 {unique} 个岗位，其中 {origins} 个有对应招聘原页。",
        "jobs": jobs,
    })


def _fetch_text(url):
    """读取已导入的公开来源，限制超时和响应大小。"""
    with httpx.stream("GET", _public_url(url), timeout=5, follow_redirects=False) as response:
        response.raise_for_status()
        content = bytearray()
        for chunk in response.iter_bytes():
            content.extend(chunk)
            if len(content) > 2_000_000:
                raise ValueError("来源页面超过读取上限")
        return _page_text(content.decode(response.encoding or "utf-8", errors="replace"))


def _cicc_json(url, *, params=None, payload=None):
    """读取中金公开详情或项目实习搜索的数据，保留原始返回值。"""
    with httpx.stream("POST" if payload is not None else "GET", url, params=params, json=payload,
                      headers={"Cache-Control": "no-cache"}, timeout=5, follow_redirects=False) as response:
        response.raise_for_status()
        content = bytearray()
        for chunk in response.iter_bytes():
            content.extend(chunk)
            if len(content) > 2_000_000:
                raise ValueError("公开岗位接口响应超过上限")
        return json.loads(content)


def _cicc_listing_open(known):
    """核对中金当前列表和详情数据具备同岗身份、有效状态及原审核正文。"""
    url = urlsplit(known["url"])
    advert_id = str(UUID(parse_qs(url.query).get("jobAdId", [""])[0]))
    archived = known["text"] or ""
    code = re.search(r"\((J\d+)\)$", archived.partition("\n")[0])
    if not code or "工作职责：" not in archived or "任职资格：" not in archived:
        return None
    detail_reply = _cicc_json(CICC_DETAIL_API, params={
        "jobAdId": advert_id, "category": 1, "PortalId": CICC_PORTAL_ID,
        "displayFields": json.dumps(["jobAdName", "Duty", "Require", "Category", "Kind", "LocId", "PostDate", "Org"]),
    })
    listing_reply = _cicc_json(CICC_LIST_API, payload={
        "Category": [3], "DisplayFields": ["Category", "Kind", "LocId", "Org", "EndTime", "PostDate"],
        "PageIndex": 0, "PageSize": 10, "PortalId": CICC_PORTAL_ID, "KeyWords": code[1],
    })
    if not isinstance(detail_reply, dict) or not isinstance(listing_reply, dict):
        return None
    detail, listing = detail_reply.get("Data"), listing_reply.get("Data")
    if detail_reply.get("Code") != 200 or listing_reply.get("Code") != 200:
        return None
    if not isinstance(detail, dict) or not isinstance(listing, list):
        return None
    match = next((entry for entry in listing if isinstance(entry, dict) and entry.get("Id") == advert_id), None)
    if not match or detail.get("Id") != advert_id:
        return None
    if not all(item.get("Status") == 1 and item.get("EndTimeInt") == 0 and str(item.get("CategoryId")) == "3"
               for item in (detail, match)):
        return None
    if detail.get("EndTime") != "0001-01-01T00:00:00" or match.get("EndTime") != "2222-02-02T00:00:00":
        return None
    title = archived.partition("\n")[0]
    duties, _, requirements = archived.partition("工作职责：")[2].partition("任职资格：")
    requirements, _, footer = requirements.rstrip().rpartition("\n")
    if " ".join(footer.split()) not in {"立即申请", "立即申请 返回列表 收藏"}:
        return None
    original_locations = archived.partition("工作地点：")[2].partition("\n")[0]
    if not all(_same_cicc_ad(item, title, original_locations) for item in (detail, match)):
        return None
    for field, archived_text in (("Duty", duties), ("Require", requirements)):
        expected = " ".join(archived_text.split())
        if not expected or not _same_cicc_text(detail.get(field), expected):
            return None
        if field in match and not _same_cicc_text(match[field], expected):
            return None
    return {"detail_api": CICC_DETAIL_API, "listing_api": CICC_LIST_API,
            "detail": detail, "listing_match": match}


def _same_cicc_text(text, expected):
    """用完整官网正文复核原有职责和资格，只归一化排版空白。"""
    return isinstance(text, str) and " ".join(text.split()) == expected


def _same_cicc_ad(item, title, original_locations):
    """使用公开职位列表与详情共有的字段核对岗位指向和地点。"""
    locations = item.get("LocNames")
    if not isinstance(locations, list) or any(not isinstance(city, str) for city in locations):
        return False
    places = {city.rsplit("·", 1)[-1].strip() for city in locations}
    archived_places = set(re.split(r"[,，、]\s*", original_locations))
    return item.get("JobAdName") == title and places == archived_places


def _renew_cicc_status(db, job_id, source, latest_evidence, observed_at):
    """新增当前状态证据而保留历史公告、审核条款及其职责来源。"""
    status_quote = '"Status":1'
    with db.transaction():
        job = db.execute(
            """SELECT application_status, deadline_kind, status_checked_at FROM jobs
               WHERE id = %s FOR UPDATE""", (job_id,),
        ).fetchone()
        current = db.execute(
            """SELECT id FROM job_sources WHERE job_id = %s AND source_kind = 'original_public_page'
                  AND source_page_url = %s ORDER BY fetched_at DESC, id DESC LIMIT 1""",
            (job_id, source["url"]),
        ).fetchone()
        if (not job or job[:2] != ("open", "no_fixed") or job[2] >= observed_at
                or not current or current[0] != source["source_id"]):
            return
        evidence_text = json.dumps({
            "detail": latest_evidence["detail"], "listing_match": latest_evidence["listing_match"],
        }, ensure_ascii=False, separators=(",", ":"))
        status_source, *_ = _write_source(db, job_id, {
            "source_kind": "application_status", "url": source["url"], "fetched_at": observed_at.isoformat(),
            "raw_record": latest_evidence, "raw_text": evidence_text,
        })
        db.execute(
            """UPDATE jobs SET status_checked_at = %s, status_source_id = %s, status_quote = %s
               WHERE id = %s""", (observed_at, status_source, status_quote, job_id),
        )


def _refresh_cicc_status(db, job_id, source):
    """通过该岗位实际公开的详情和列表复核无固定截止的开放状态。"""
    current = db.execute(
        """SELECT application_status, deadline_kind, status_checked_at
           FROM jobs WHERE id = %s""", (job_id,),
    ).fetchone()
    if not current or current[:2] != ("open", "no_fixed"):
        return
    observed_at = datetime.now(timezone.utc)
    if (observed_at - current[2]).total_seconds() < 24 * 60 * 60:
        return
    try:
        if result := _cicc_listing_open(source):
            _renew_cicc_status(db, job_id, source, result, observed_at)
    except (httpx.HTTPError, ValueError):
        return


def _job_sources(db, job_id):
    """按最近采集顺序读取该岗位的原文和出处。"""
    with db.cursor(row_factory=dict_row) as cursor:
        return cursor.execute(
            """SELECT id AS source_id, source_page_url AS url, fetched_at, raw_text AS text,
                      source_kind
               FROM job_sources WHERE job_id = %s ORDER BY fetched_at DESC, id DESC""",
            (job_id,),
        ).fetchall()


def _refresh_source(db, job_id, known, new_text):
    """保存发生变化的原文，停用同页旧条款及来源审阅结论。"""
    with db.transaction():
        db.execute("SELECT id FROM jobs WHERE id = %s FOR UPDATE", (job_id,)).fetchone()
        current = db.execute(
            """SELECT id FROM job_sources WHERE job_id = %s AND source_kind = %s AND source_page_url = %s
               ORDER BY fetched_at DESC, id DESC LIMIT 1""", (job_id, known["source_kind"], known["url"]),
        ).fetchone()
        if not current or current[0] != known["source_id"]:
            return
        observed_at = datetime.now(timezone.utc).isoformat()
        key = _source_key(known["source_kind"], known["url"], observed_at)
        renewed = _write_source(db, job_id, {
            "url": known["url"], "source_kind": known["source_kind"],
            "fetched_at": observed_at, "raw_text": new_text,
        })
        _write_requirements(db, job_id, [], {key: renewed}, False)
        db.execute(
            """UPDATE jobs SET application_status = 'unknown', requirements_reviewed_at = NULL,
                  status_checked_at = %s, status_source_id = %s, status_quote = NULL, apply_url = NULL
               WHERE id = %s""", (_timestamp(observed_at), renewed[0], job_id),
        )


def read_sources(db, job_id: int, *, refresh: bool = False) -> list[dict]:
    """读取本岗来源，可重新读取最近发现的公开招聘原页。"""
    sources = _job_sources(db, job_id)
    if refresh:
        latest = {}
        for source in sources:
            if source["source_kind"] == "original_public_page":
                latest.setdefault(source["url"], source)
        for url, source in latest.items():
            original = urlsplit(url)
            if original.hostname == "cicc.zhiye.com" and original.path == "/custom/projectxq":
                _refresh_cicc_status(db, job_id, source)
                continue
            try:
                text = _fetch_text(url)
            except (httpx.HTTPError, ValueError):
                continue
            if text.strip() and source["text"] != text:
                _refresh_source(db, job_id, source, text)
        sources = _job_sources(db, job_id)
    for source in sources:
        source["fetched_at"] = source["fetched_at"].isoformat()
    return sources


def main():
    """根据 JSON Lines 清单导入已实际访问的来源。"""
    from app.db import connect

    parser = argparse.ArgumentParser(description="导入逐岗采集清单")
    parser.add_argument("--manifest", required=True, type=Path)
    args = parser.parse_args()
    lines = args.manifest.read_text(encoding="utf-8-sig").splitlines()
    pages = [json.loads(line) for line in lines if line.strip()]
    with connect() as db:
        count = collect_pages(db, pages, _fetch_text)
    print(f"导入 {count} 个去重岗位")


if __name__ == "__main__":
    main()
