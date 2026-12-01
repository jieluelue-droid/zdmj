from uuid import uuid4

import pytest


@pytest.fixture
def seed_job(db):
    """提供测试岗位工厂，默认有当时开放且已审阅的本岗证据。"""
    def create(**overrides):
        """将独立的测试岗位通过生产导入入口写入独享数据库。"""
        from app.jobs.store import import_snapshot

        source_job_id = overrides.pop("source_job_id", uuid4().hex)
        title = overrides.pop("title", "财务综合岗")
        city = overrides.pop("city", "北京")
        locations = overrides.pop("locations", [city] if city else [])
        direction = overrides.pop("direction", "财务")
        duty = overrides.pop("duty", "独立完成对账")
        salary = overrides.pop("salary", None)
        required_year = overrides.pop("required_year", 2027)
        status = overrides.pop("application_status", "open")
        quote = {"open": "报名已开放", "closed": "报名已结束", "upcoming": "报名尚未开放"}.get(status)
        deadline_at = overrides.pop("deadline_at", None)
        deadline_on = overrides.pop("deadline_on", None)
        if deadline_at and deadline_on is None:
            deadline_on = deadline_at.date().isoformat()
        deadline_kind = overrides.pop("deadline_kind", "exact")
        if deadline_kind == "exact" and deadline_on is None:
            deadline_on = "2099-12-31"
        checked_at = overrides.pop("status_checked_at", "2026-11-25T09:00:00+08:00")
        reviewed_at = overrides.pop("requirements_reviewed_at", "2026-11-25T09:00:00+08:00")
        fetched_at = overrides.pop("fetched_at", "2026-11-25T08:00:00+08:00")
        rules = list(overrides.pop("requirements", []))
        if required_year:
            rules.insert(0, {"kind": "graduate_class", "operator": "eq",
                             "operand": required_year, "evidence_quote": f"仅限{required_year}届"})
        source_text = [title, quote, duty, salary, *(rule["evidence_quote"] for rule in rules)]
        job = {
            "source_job_id": source_job_id, "title": title, "company_name": "测试央企",
            "application_status": status, "status_source_key": "fixture",
            "status_quote": quote, "status_checked_at": checked_at,
            "deadline_on": deadline_on, "deadline_at": deadline_at, "deadline_kind": deadline_kind,
            "deadline_timezone": "Asia/Shanghai", "requirements_reviewed_at": reviewed_at,
            "locations": locations, "direction": direction,
            "sources": [{
                "source_key": "fixture", "source_kind": "original_public_page",
                "url": f"https://example.test/{source_job_id}", "fetched_at": fetched_at,
                "raw_text": "\n".join(text for text in source_text if text),
                "duties": [duty] if duty else [],
            }],
            "requirements": [{"strength": "required", "source_key": "fixture", "clause_no": index, **rule}
                             for index, rule in enumerate(rules, 1)],
            **overrides,
        }
        import_snapshot(db, {"jobs": [job]})
        return db.execute("SELECT id FROM jobs WHERE source_job_id = %s", (source_job_id,)).fetchone()[0]

    return create
