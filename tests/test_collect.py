from pathlib import Path

import pytest


FIXTURES = Path(__file__).parent / "fixtures"


@pytest.mark.parametrize(("opened", "closed", "expected"), [
    (None, None, "unknown"),
    (None, "报名已结束", "closed"),
    ("报名已开放", "另一来源称已结束", "unknown"),
    ("报名已开放", None, "open"),
])
def test_reviewed_status_needs_current_announcement(opened, closed, expected):
    """独立验证在架、开放、关闭和来源冲突的边界。"""
    from app.jobs.collect import reviewed_status

    assert reviewed_status(site_active=True, open_quote=opened, closed_quote=closed) == expected


def fixture_manifest():
    """构造离线夹具的采集清单，记录该测试公告中的实际原句。"""
    return {
        "site_job_id": "demo-fixture-finance",
        "title": "财务综合岗（测试夹具）",
        "platform_url": "https://example.test/list",
        "platform_detail_url": "https://example.test/jobs/demo-fixture-finance",
        "source_url": "https://example.test/origin",
        "fetched_at": "2026-12-01T10:00:00+08:00",
        "source_fetched_at": "2026-12-01T10:01:00+08:00",
        "open_quote": "报名已开放",
        "deadline_kind": "no_fixed",
        "requirements_reviewed_at": "2026-12-01T10:02:00+08:00",
        "apply_url": "https://example.test/apply",
        "locations": ["北京"],
        "duties": ["负责月末对账"],
        "requirements": [{"kind": "degree", "strength": "required", "operator": "at_least",
                          "operand": "本科", "evidence_quote": "本科及以上学历"}],
    }


def fetch_fixture(url):
    """按真实传入的不同地址读取对应的本地 HTML 夹具。"""
    fixture = {"https://example.test/list": "jobs-list.html",
               "https://example.test/origin": "jobs-origin.html"}[url]
    return (FIXTURES / fixture).read_text(encoding="utf-8")


def test_collect_pages_persists_independent_source_and_application_links(db):
    """采集离线公告后使用实际公告原文核查状态和同岗职责。"""
    from app.jobs.collect import collect_pages, read_sources
    from app.jobs.store import export_snapshot

    row = fixture_manifest()
    assert collect_pages(db, [row], fetch_fixture) == 1
    job, = export_snapshot(db)["jobs"]
    assert job["application_status"] == "open"
    assert job["apply_url"] == "https://example.test/apply"
    job_id = db.execute("SELECT id FROM jobs").fetchone()[0]
    sources = read_sources(db, job_id)
    assert {source["url"] for source in sources} == {
        "https://example.test/list", "https://example.test/origin",
    }
    origin = next(source for source in sources if source["url"].endswith("/origin"))
    assert origin["source_id"] > 0
    assert "负责月末对账" in origin["text"]
    assert origin["fetched_at"] is not None


def test_listing_only_cannot_supply_readiness_metadata(db):
    """即使人工标记在架也不能从平台列表取得已核实状态与完整条款。"""
    from app.jobs.collect import collect_pages
    from app.jobs.store import export_snapshot

    row = fixture_manifest()
    row.update(source_url=None, open_quote=None, duties=[], requirements=[], site_active=True)
    collect_pages(db, [row], fetch_fixture)
    job, = export_snapshot(db)["jobs"]
    assert job["application_status"] == "unknown"
    assert job["requirements_reviewed_at"] is None
    assert job["apply_url"] is None


def test_refresh_changed_announcement_requires_rechecking(db, monkeypatch):
    """刷新发现原文变化后保存新快照并停用旧的资格结论。"""
    from app.jobs import collect
    from app.jobs.store import export_snapshot

    collect.collect_pages(db, [fixture_manifest()], fetch_fixture)
    job_id = db.execute("SELECT id FROM jobs").fetchone()[0]
    monkeypatch.setattr(collect, "_fetch_text", lambda url: "财务综合岗（测试夹具）\n报名已结束")
    current = collect.read_sources(db, job_id, refresh=True)
    assert any("报名已结束" in source["text"] for source in current)
    job, = export_snapshot(db)["jobs"]
    assert job["application_status"] == "unknown"
    assert job["requirements_reviewed_at"] is None
    assert all(rule["retired_at"] is not None for rule in job["requirements"])
