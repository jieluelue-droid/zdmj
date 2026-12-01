from pathlib import Path
from datetime import datetime, timezone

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
    # 模拟原公告刷新后明确显示报名已结束。
    monkeypatch.setattr(collect, "_fetch_text", lambda url: "财务综合岗（测试夹具）\n报名已结束")
    current = collect.read_sources(db, job_id, refresh=True)
    assert any("报名已结束" in source["text"] for source in current)
    job, = export_snapshot(db)["jobs"]
    assert job["application_status"] == "unknown"
    assert job["requirements_reviewed_at"] is None
    assert all(rule["retired_at"] is not None for rule in job["requirements"])


def test_new_announcement_snapshot_cannot_reuse_superseded_open_quote(db):
    """更新原公告而失去开放原句时，保留历史并停用旧的报名结论。"""
    from app.jobs.collect import collect_pages
    from app.jobs.store import export_snapshot

    previous = fixture_manifest()
    collect_pages(db, [previous], fetch_fixture)
    revised = {
        **previous, "fetched_at": "2026-12-02T10:00:00+08:00",
        "source_fetched_at": "2026-12-02T10:01:00+08:00",
        "source_text": "财务综合岗（测试夹具）\n招聘信息正在更新",
        "open_quote": None, "duties": [], "requirements": [], "requirements_reviewed_at": None,
    }
    collect_pages(db, [revised], fetch_fixture)
    collect_pages(db, [previous], fetch_fixture)
    job, = export_snapshot(db)["jobs"]
    assert job["application_status"] == "unknown"
    assert job["apply_url"] is None
    assert any("报名已开放" in source["raw_text"] for source in job["sources"])


@pytest.mark.parametrize(("footer", "listing_status", "compact_listing", "changed_duty", "expected"), [
    ("立即申请 返回列表 收藏", 1, False, False, "eligible"),
    ("立即申请", 1, True, False, "eligible"),
    ("立即申请", 2, True, False, "verify_source"),
    ("立即申请", 1, True, True, "verify_source"),
])
def test_cicc_refresh_requires_same_current_job_on_publisher_sources(
    db, monkeypatch, footer, listing_status, compact_listing, changed_duty, expected,
):
    """复核需有该岗位的原公告与有效列表，已审核条款及旧证据随复核保留。"""
    from app.jobs import collect
    from app.jobs.eligibility import assess_job

    advert_id = "d34db33f-dead-40bc-8390-9499489b0111"
    row = fixture_manifest()
    row.update(
        title="模拟财务实习生(J10000)", source_url=f"https://cicc.zhiye.com/custom/projectxq?jobAdId={advert_id}",
        source_text="模拟财务实习生(J10000)\n工作地点：北京市\n工作职责：\n负责月末对账\n"
                    f"任职资格：\n本科及以上学历\n{footer}",
        open_quote="立即申请", fetched_at="2026-11-28T15:00:00+08:00",
        source_fetched_at="2026-11-28T16:00:00+08:00",
        requirements_reviewed_at="2026-11-28T17:00:00+08:00")
    collect.collect_pages(db, [row], fetch_fixture)
    job_id = db.execute("SELECT id FROM jobs").fetchone()[0]
    data = {"Id": advert_id, "JobAdName": row["title"], "CategoryId": "3", "LocNames": ["北京市"],
            "Duty": "负责月末对账", "Require": "本科及以上学历", "Status": 1, "EndTimeInt": 0,
            "EndTime": "0001-01-01T00:00:00"}

    listing = {**data, "Status": listing_status, "EndTime": "2222-02-02T00:00:00"}
    if compact_listing:
        listing = {key: value for key, value in listing.items() if key not in {"Duty", "Require"}}
    if changed_duty:
        data["Duty"] = "仅整理报销材料"

    def current_ad(url, **kwargs):
        """模拟与浏览器一致的详情及招聘列表查询响应。"""
        if url.endswith("GetJobAdInfo"):
            return {"Code": 200, "Data": data}
        return {"Code": 200, "Data": [listing]}

    monkeypatch.setattr(collect, "_cicc_json", current_ad, raising=False)
    collect.read_sources(db, job_id, refresh=True)
    result = assess_job(db, job_id, {"degree": "本科"}, datetime.now(timezone.utc))
    assert result["state"] == expected
    sources = collect.read_sources(db, job_id)
    assert any(source["source_kind"] == "original_public_page" for source in sources)
    if expected == "eligible":
        new_status = next(source for source in sources if source["source_kind"] == "application_status")
        assert '"Status":1' in new_status["text"]
        assert len(result["evidence"]) == 2
