import argparse
from datetime import date, datetime, timezone
import json
from pathlib import Path
import re

from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb


SOURCE_SITE = "zhidianmijin.com.cn"
JOB_FIELDS = (
    "title", "employer_job_code", "platform_detail_url", "apply_url", "company_source_id",
    "company_name", "company_nature", "employer_name", "location_raw", "locations", "direction",
    "recruitment_type", "category", "employment_type", "published_on", "deadline_on",
    "deadline_at", "deadline_raw", "deadline_kind", "deadline_timezone", "site_active",
)
SOURCE_KIND_CAN_VERIFY = frozenset({"original_public_page", "platform_detail", "application_status"})


def _source_key(kind, url, observed):
    """用页面和实际采集时刻或归档日期生成稳定键。"""
    if len(observed) > 10:
        observed = _timestamp(observed).astimezone(timezone.utc).isoformat()
    else:
        date.fromisoformat(observed)
    return json.dumps([kind, url, observed], ensure_ascii=False, separators=(",", ":"))


def _timestamp(value):
    """读取含时区的时间并拒绝语义不明确的时间。"""
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if value is None or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("采集或审阅时间须包含时区")
    return value


def _archive_source(kind, url, record, collected_on, *, text=None, fetched_at=None):
    """保留历史来源的原文、原始数据和记录精度。"""
    observed = fetched_at or record.get("fetched_at") or collected_on
    source = {
        "source_key": _source_key(kind, url, observed),
        "source_kind": kind,
        "url": url,
        "raw_record": record,
        "raw_text": text or record.get("visible_text"),
        "source_label": record.get("source_label"),
    }
    if len(observed) > 10:
        source["fetched_at"] = observed
    else:
        source["raw_record"] = {
            **record, "_archived_observation": {"value": observed, "precision": "date"},
        }
    return source


def _legacy_job(job, snapshot):
    """将最初四岗样本的独立页面按来源映射为通用入库格式。"""
    homepage = job.get("homepage", {})
    listing = job.get("search_result", {})
    detail = job.get("detail_check", {})
    original = job.get("original_public_page", {})
    data = homepage.get("data", {})
    company = homepage.get("company_context", {})
    original_values = original.get("values", {})
    collected_on = snapshot["collected_on"]
    sources = []
    by_kind = {}
    for kind, url, record, observed, raw_text in (
        ("homepage", homepage.get("url"), homepage, None, None),
        ("search_result", listing.get("url"), listing, None, None),
        ("platform_detail", job.get("platform_detail_url"), detail, detail.get("checked_at"),
         detail.get("page_title")),
        ("original_public_page", original.get("resolved_url"), original, None,
         "\n".join(f"{name}：{value}" for name, value in original_values.items())),
    ):
        if url and record:
            by_kind[kind] = _archive_source(kind, url, record, collected_on, text=raw_text,
                                            fetched_at=observed)
            sources.append(by_kind[kind])
    title = job["job_title"]
    employer_code = re.search(r"\((J\d+)\)$", title)
    graduate_year = re.search(r"(20\d{2})届", title)
    location_raw = data.get("city")
    locations = re.split(r"[,，、]\s*", location_raw) if location_raw else []
    deadline = listing.get("deadline_on")
    deadline_raw = listing.get("deadline_label")
    clauses = []
    homepage_source = by_kind.get("homepage", {})
    if homepage_source.get("raw_text"):
        if graduate_year and title in homepage_source["raw_text"]:
            clauses.append(("graduate_class", "required", "eq", int(graduate_year[1]), title))
        degree = data.get("degree")
        if degree and degree in homepage_source["raw_text"]:
            operator = "at_least" if degree.endswith("及以上") else "eq"
            clauses.append(("degree", "required", operator, degree.removesuffix("及以上"), degree))
        major = data.get("major_requirement")
        if major and major in homepage_source["raw_text"]:
            majors = re.split(r"[,，、]\s*", major)
            operator = "manual" if any(item.endswith("类") for item in majors) else "one_of"
            clauses.append(("major", "required", operator, majors, major))
    requirements = [
        {"source_key": homepage_source["source_key"], "clause_no": pos, "kind": kind,
         "strength": strength, "operator": operator, "operand": operand, "evidence_quote": quote}
        for pos, (kind, strength, operator, operand, quote) in enumerate(clauses, 1)
    ]
    if "有经验者优先" in original_values.get("岗位描述", ""):
        requirements.append({
            "source_key": by_kind["original_public_page"]["source_key"], "clause_no": 1,
            "kind": "experience_years", "strength": "preferred", "operator": "manual",
            "evidence_quote": "有经验者优先",
        })
    return {
        "source_job_id": job["site_job_id"], "title": title,
        "employer_job_code": employer_code[1] if employer_code else None,
        "platform_detail_url": job.get("platform_detail_url"),
        "company_source_id": company.get("id"),
        "company_name": listing.get("company_name") or company.get("name"),
        "company_nature": listing.get("company_nature") or data.get("companyNature"),
        "employer_name": original_values.get("招聘单位") or data.get("employerName"),
        "location_raw": location_raw, "locations": locations,
        "recruitment_type": data.get("position_type") or data.get("positionType"),
        "category": data.get("category"), "employment_type": original_values.get("工作性质"),
        "published_on": listing.get("published_on"), "deadline_on": deadline,
        "deadline_raw": deadline_raw,
        "deadline_kind": "exact" if deadline else ("no_fixed" if deadline_raw == "无固定截止日期" else "unknown"),
        "deadline_timezone": snapshot.get("timezone"),
        "site_active": data.get("isActive"), "sources": sources, "requirements": requirements,
    }


def _validate_quote(quote, text):
    """要求资格、职责或状态证据逐字出现于该岗位的来源。"""
    if not isinstance(quote, str) or not quote.strip() or not text or quote not in text:
        raise ValueError("证据原句不在对应岗位的来源原文中")


def _write_source(db, job_id, source):
    """按稳定身份写入不可变来源并返回其数据库记录。"""
    kind = source["source_kind"]
    url = source["url"]
    fetched = source.get("fetched_at")
    observed = fetched or source["raw_record"]["_archived_observation"]["value"]
    computed_key = _source_key(kind, url, observed)
    archived = (source.get("raw_record") or {}).get("_archived_observation")
    if archived:
        computed_key = _source_key(kind, url, archived["value"])
    raw_text = source.get("raw_text")
    duties = source.get("duties", [])
    if not isinstance(duties, list):
        raise ValueError("职责应为原句数组")
    for quote in duties:
        _validate_quote(quote, raw_text)
    raw = source.get("raw_record")
    db.execute(
        """INSERT INTO job_sources
            (job_id, source_key, source_kind, source_page_url, fetched_at, raw_record, raw_text,
             duties, source_label, source_type, original_url)
           VALUES (%s, %s, %s, %s, COALESCE(%s, clock_timestamp()), %s, %s, %s, %s, %s, %s)
           ON CONFLICT (job_id, source_key) DO NOTHING""",
        (job_id, computed_key, kind, url, _timestamp(fetched) if fetched else None,
         Jsonb(raw) if raw is not None else None, raw_text, Jsonb(duties), source.get("source_label"),
         source.get("source_type"), source.get("original_url")),
    )
    return db.execute(
        """SELECT id, fetched_at, raw_text, source_kind, source_page_url
           FROM job_sources WHERE job_id = %s AND source_key = %s""",
        (job_id, computed_key),
    ).fetchone()


def _write_requirements(db, job_id, clauses, sources, restoring):
    """保存条款历史，按更新时间退役被同一页面取代的条款。"""
    previous = db.execute(
        """SELECT s.source_kind, s.source_page_url, r.kind, r.operator, r.operand, r.field_key
           FROM job_requirements AS r JOIN job_sources AS s ON s.id = r.source_id
           WHERE r.job_id = %s AND r.retired_at IS NULL AND r.strength = 'required'""",
        (job_id,),
    ).fetchall()
    for clause in clauses:
        source_id, _, text, _, _ = sources[clause["source_key"]]
        quote = clause["evidence_quote"]
        _validate_quote(quote, text)
        operand = clause.get("operand")
        db.execute(
            """INSERT INTO job_requirements
                (job_id, source_id, clause_no, kind, strength, operator, operand, field_key,
                 evidence_quote, retired_at)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (source_id, clause_no) DO NOTHING""",
            (job_id, source_id, clause["clause_no"], clause["kind"], clause["strength"],
             clause["operator"], Jsonb(operand) if operand is not None else None,
             clause.get("field_key"), quote, clause.get("retired_at") if restoring else None),
        )
    if restoring:
        return False
    db.execute(
        """UPDATE job_requirements AS r
           SET retired_at = replacement.fetched_at
           FROM job_sources AS original
           JOIN LATERAL (
               SELECT min(fetched_at) AS fetched_at FROM job_sources AS newer
               WHERE newer.job_id = original.job_id AND newer.source_kind = original.source_kind
                 AND newer.source_page_url = original.source_page_url
                 AND newer.fetched_at > original.fetched_at
           ) AS replacement ON replacement.fetched_at IS NOT NULL
           WHERE r.source_id = original.id AND r.job_id = %s AND r.retired_at IS NULL""",
        (job_id,),
    )
    current = db.execute(
        """SELECT s.source_kind, s.source_page_url, r.kind, r.operator, r.operand, r.field_key
           FROM job_requirements AS r JOIN job_sources AS s ON s.id = r.source_id
           WHERE r.job_id = %s AND r.retired_at IS NULL AND r.strength = 'required'""",
        (job_id,),
    ).fetchall()
    return any(rule not in current for rule in previous)


def _status_values(job, sources):
    """关联状态来源，并检查肯定状态有对应公告的逐字依据。"""
    status = job.get("application_status", "unknown")
    checked_at = job.get("status_checked_at")
    source_key = job.get("status_source_key")
    quote = job.get("status_quote")
    source = sources[source_key] if source_key else None
    if status != "unknown":
        if not source or source[3] not in SOURCE_KIND_CAN_VERIFY or checked_at is None:
            raise ValueError("已核实的状态须引用实际招聘公告并注明核实时间")
        _validate_quote(quote, source[2])
    if source and checked_at and _timestamp(checked_at) < source[1]:
        raise ValueError("核实时间早于原文采集时间")
    return status, _timestamp(checked_at) if checked_at else None, source[0] if source else None, quote


def _import_job(db, job, *, restoring):
    """锁定独立岗位后原子新增来源、资格历史和摘要。"""
    key = (job.get("source_site", SOURCE_SITE), job["source_job_id"])
    inserted = db.execute(
        """INSERT INTO jobs (source_site, source_job_id, title)
           VALUES (%s, %s, %s) ON CONFLICT (source_site, source_job_id) DO NOTHING
           RETURNING id""",
        (*key, job["title"]),
    ).fetchone()
    job_id, prior_checked_at = db.execute(
        """SELECT id, status_checked_at FROM jobs
           WHERE source_site = %s AND source_job_id = %s FOR UPDATE""", key,
    ).fetchone()
    previous_at = db.execute("SELECT max(fetched_at) FROM job_sources WHERE job_id = %s",
                             (job_id,)).fetchone()[0]
    sources = {}
    for source in job["sources"]:
        if fetched_at := source.get("fetched_at"):
            fallback = _source_key(source["source_kind"], source["url"], fetched_at)
        else:
            fallback = None
        alias = source.get("source_key") or fallback
        if alias is None or alias in sources:
            raise ValueError("每岗的来源键须可追溯并保持唯一")
        sources[alias] = _write_source(db, job_id, source)
    if not sources:
        raise ValueError("岗位须包含至少一条来源")
    restore_history = restoring and bool(inserted)
    review_invalidated = _write_requirements(
        db, job_id, job.get("requirements", []), sources, restore_history,
    )
    status, checked_at, source_id, quote = _status_values(job, sources)
    latest_at = max(source[1] for source in sources.values())
    if previous_at is None or latest_at > previous_at or (checked_at and (
        prior_checked_at is None or checked_at > prior_checked_at
    )):
        fields = {field: job.get(field) for field in JOB_FIELDS}
        locations = fields["locations"] or []
        if not isinstance(locations, list) or any(not isinstance(item, str) for item in locations):
            raise ValueError("地点应为文本数组")
        fields["locations"] = Jsonb(locations)
        fields["deadline_kind"] = fields["deadline_kind"] or ("exact" if fields["deadline_on"] else "unknown")
        if fields["deadline_at"]:
            fields["deadline_at"] = _timestamp(fields["deadline_at"])
        reviewed_at = job.get("requirements_reviewed_at")
        fields["requirements_reviewed_at"] = _timestamp(reviewed_at) if reviewed_at and not review_invalidated else None
        if prior_checked_at is None or (checked_at is not None and checked_at >= prior_checked_at):
            fields.update(application_status=status, status_checked_at=checked_at,
                          status_source_id=source_id, status_quote=quote)
        assignments = sql.SQL(", ").join(
            sql.SQL("{} = %s").format(sql.Identifier(field)) for field in fields
        )
        db.execute(sql.SQL("UPDATE jobs SET {} WHERE id = %s").format(assignments),
                   (*fields.values(), job_id))
    elif review_invalidated:
        db.execute("UPDATE jobs SET requirements_reviewed_at = NULL WHERE id = %s", (job_id,))
    return key


def import_snapshot(db, snapshot: dict) -> int:
    """导入原始样本或本工具的导出文件，返回去重岗位数。"""
    with db.transaction():
        keys = set()
        for raw_job in snapshot["jobs"]:
            job = raw_job if "sources" in raw_job else _legacy_job(raw_job, snapshot)
            keys.add(_import_job(db, job, restoring=snapshot.get("format_version") == 1))
        entries = snapshot.get("coverage_entries") or []
        if not entries and snapshot.get("collected_on") and snapshot.get("coverage"):
            entries = [{"collected_on": snapshot["collected_on"], "coverage": snapshot["coverage"]}]
        for entry in entries:
            db.execute("INSERT INTO job_snapshot_coverage VALUES (%s, %s) ON CONFLICT DO NOTHING",
                       (entry["collected_on"], entry["coverage"]))
    return len(keys)


def import_missing_snapshot(db, snapshot: dict) -> tuple[int, int]:
    """部署时按来源和站内编号补齐缺岗，返回实际新增数及事务内数据库总数。"""
    candidates = {}
    for raw in snapshot["jobs"]:
        job = raw if "sources" in raw else _legacy_job(raw, snapshot)
        key = job.get("source_site", SOURCE_SITE), job["source_job_id"]
        candidates.setdefault(key, []).append(job)
    with db.transaction():
        # 将查重与写入串行化，覆盖并发发布及普通导入；学生可继续读取岗位。
        db.execute("LOCK TABLE jobs IN SHARE ROW EXCLUSIVE MODE")
        existing = db.execute(
            """SELECT j.source_site, j.source_job_id FROM jobs j
               JOIN unnest(%s::text[], %s::text[]) AS incoming(site, job_id)
                 ON (j.source_site, j.source_job_id) = (incoming.site, incoming.job_id)""",
            ([site for site, _ in candidates], [job_id for _, job_id in candidates]),
        ).fetchall()
        for key in existing:
            del candidates[key]
        missing = [job for records in candidates.values() for job in records]
        added = import_snapshot(db, {**snapshot, "jobs": missing})
        total = db.execute("SELECT count(*) FROM jobs").fetchone()[0]
    return added, total


def export_snapshot(db) -> dict:
    """在一次一致读取中导出岗位、稳定来源键、条款沿革和采集范围。"""
    with db.cursor(row_factory=dict_row) as cursor:
        result = cursor.execute(
            """SELECT COALESCE((
                   SELECT jsonb_agg(
                       (to_jsonb(j) - 'id' - 'status_source_id') ||
                       jsonb_build_object(
                           'status_source_key', status.source_key,
                           'sources', COALESCE((
                               SELECT jsonb_agg((to_jsonb(s) - 'id' - 'job_id' - 'source_page_url') ||
                                      jsonb_build_object('url', s.source_page_url)
                                      ORDER BY s.fetched_at, s.source_key)
                               FROM job_sources AS s WHERE s.job_id = j.id
                           ), '[]'::jsonb),
                           'requirements', COALESCE((
                               SELECT jsonb_agg((to_jsonb(r) - 'id' - 'job_id' - 'source_id') ||
                                      jsonb_build_object('source_key', s.source_key)
                                      ORDER BY s.fetched_at, s.source_key, r.clause_no)
                               FROM job_requirements AS r JOIN job_sources AS s ON s.id = r.source_id
                               WHERE r.job_id = j.id
                           ), '[]'::jsonb)
                       ) ORDER BY j.source_job_id, j.source_site
                   )
                   FROM jobs AS j LEFT JOIN job_sources AS status ON j.status_source_id = status.id
               ), '[]'::jsonb) AS jobs,
               COALESCE((SELECT jsonb_agg(to_jsonb(c) ORDER BY collected_on, coverage)
                         FROM job_snapshot_coverage AS c), '[]'::jsonb) AS coverage_entries"""
        ).fetchone()
    entries = result["coverage_entries"]
    return {
        "format_version": 1, "collected_on": entries[-1]["collected_on"] if entries else None,
        "coverage": "\n".join(dict.fromkeys(entry["coverage"] for entry in entries)), **result,
    }


def main():
    """执行岗位快照的命令行导入或导出。"""
    from app.db import connect

    parser = argparse.ArgumentParser(description="导入或导出岗位快照")
    parser.add_argument("command", choices=("import", "import-missing", "export"))
    parser.add_argument("file", type=Path)
    args = parser.parse_args()
    if args.command == "import-missing":
        snapshot = json.loads(args.file.read_text(encoding="utf-8-sig"))
        with connect() as db:
            added, total = import_missing_snapshot(db, snapshot)
        print(f"jobs_added={added} jobs_total={total}")
    elif args.command == "import":
        snapshot = json.loads(args.file.read_text(encoding="utf-8-sig"))
        with connect() as db:
            count = import_snapshot(db, snapshot)
        print(f"导入 {count} 个去重岗位")
    else:
        with connect() as db:
            snapshot = export_snapshot(db)
        args.file.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
