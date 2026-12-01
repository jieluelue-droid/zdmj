import argparse
from datetime import datetime, timezone
from html.parser import HTMLParser
import json
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from psycopg.rows import dict_row

from app.jobs.store import (
    JOB_FIELDS, _source_key, _timestamp, _validate_quote, _write_requirements, _write_source,
    import_snapshot,
)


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
