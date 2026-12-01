import json
from pathlib import Path

from psycopg import IntegrityError
import pytest


def test_archive_date_is_kept_in_the_stable_source_key():
    """仅有归档日期的来源用日期而非当前时刻生成稳定键。"""
    from app.jobs.store import _source_key

    assert _source_key("search_result", "https://example.test/list", "2026-12-01") == (
        '["search_result","https://example.test/list","2026-12-01"]'
    )


def source_job(job_id, title, *, year=2027, fetched_at="2026-12-01T10:00:00+08:00"):
    """构造同一公告中独立编号的测试岗位。"""
    quote = f"{title}只接受{year}届学生。"
    return {
        "source_job_id": job_id,
        "title": title,
        "requirements_reviewed_at": fetched_at,
        "sources": [{"source_key": "notice", "source_kind": "original_public_page",
                     "url": "https://example.test/announcement", "fetched_at": fetched_at,
                     "raw_text": quote}],
        "requirements": [{"source_key": "notice", "clause_no": 1, "kind": "graduate_class",
                          "strength": "required", "operator": "eq", "operand": year,
                          "evidence_quote": quote}],
    }


def test_sample_import_is_idempotent(db):
    """重复导入四岗样本时保留唯一岗位与两份薪资原文。"""
    from app.jobs.store import export_snapshot, import_snapshot

    sample = json.loads(Path("data/岗位样本-2026-12-01.json").read_text(encoding="utf-8-sig"))
    assert import_snapshot(db, sample) == import_snapshot(db, sample) == 4
    result = export_snapshot(db)
    assert len(result["jobs"]) == 4
    assert len({job["source_job_id"] for job in result["jobs"]}) == 4
    assert all(job["sources"] for job in result["jobs"])
    assert len(next(job for job in result["jobs"] if job["title"] == "纺纱工")["sources"]) == 4
    textile = next(job for job in result["jobs"] if job["title"] == "纺纱工")
    assert "3000-4000元/月" in next(source["raw_text"] for source in textile["sources"]
                                       if source["source_kind"] == "homepage")
    assert "3000元以上/月" in next(source["raw_text"] for source in textile["sources"]
                                       if source["source_kind"] == "original_public_page")
    picc = next(job for job in result["jobs"] if "J81041" in job["title"])
    assert next(source["raw_record"]["data"]["graduate_classes"] for source in picc["sources"]
                if source["source_kind"] == "homepage") == []
    assert any(clause["operand"] == 2027 and "2027届校招" in clause["evidence_quote"]
               for clause in picc["requirements"])
    assert import_snapshot(db, result) == 4
    assert export_snapshot(db) == result


def test_same_announcement_has_independent_source_ownership(db):
    """同一公告的两个岗位各自拥有来源，外键拒绝交叉引用。"""
    from app.jobs.store import export_snapshot, import_snapshot

    first = source_job("j1", "岗位一")
    second = source_job("j2", "岗位二")
    assert import_snapshot(db, {"jobs": [first, second, first]}) == 2
    jobs = export_snapshot(db)["jobs"]
    assert [job["requirements"][0]["evidence_quote"] for job in jobs] == [
        "岗位一只接受2027届学生。", "岗位二只接受2027届学生。",
    ]
    ownership = db.execute("SELECT job_id, id FROM job_sources ORDER BY job_id").fetchall()
    with pytest.raises(IntegrityError), db.transaction():
        db.execute("UPDATE job_requirements SET source_id = %s WHERE job_id = %s",
                   (ownership[1][1], ownership[0][0]))


def test_revision_retires_previous_hard_rule_and_resets_review(db):
    """相同公告修订届别后，旧条件退役并要求重新审阅。"""
    from app.jobs.store import export_snapshot, import_snapshot

    old = source_job("j1", "岗位一")
    revised = source_job("j1", "岗位一", year=2028, fetched_at="2026-12-02T10:00:00+08:00")
    import_snapshot(db, {"jobs": [old]})
    import_snapshot(db, {"jobs": [revised]})
    import_snapshot(db, {"jobs": [old]})
    result = export_snapshot(db)
    job, = result["jobs"]
    assert job["requirements_reviewed_at"] is None
    assert len(job["sources"]) == 2
    assert {clause["operand"]: clause["retired_at"] is None for clause in job["requirements"]} == {
        2027: False, 2028: True,
    }
    db.execute("DELETE FROM jobs")
    assert import_snapshot(db, result) == 1
    assert export_snapshot(db) == result


def test_import_missing_preserves_existing_history_and_composite_keys(db):
    """补齐缺岗时保留已有履历，站点不同的同号岗位各自入库。"""
    from app.jobs.store import export_snapshot, import_missing_snapshot, import_snapshot

    original = source_job("same", "原岗位")
    revised = source_job("same", "更新的岗位", year=2028, fetched_at="2026-12-02T12:00:00+08:00")
    import_snapshot(db, {"jobs": [original, revised]})
    before = export_snapshot(db)["jobs"][0]
    another = {**source_job("same", "另一站点的岗位"), "source_site": "other.example"}
    new = source_job("new", "新岗位")
    stale = source_job("same", "不应覆盖已有岗位", year=2025, fetched_at="2026-11-29T10:00:00+08:00")
    incoming = {"jobs": [stale, another, new, new]}
    assert import_missing_snapshot(db, incoming) == (2, 3)
    assert import_missing_snapshot(db, incoming) == (0, 3)
    after = next(j for j in export_snapshot(db)["jobs"]
                 if (j["source_site"], j["source_job_id"]) == (before["source_site"], before["source_job_id"]))
    assert after == before


def test_concurrent_missing_imports_count_each_insert_once(schema):
    """两份相同快照并发部署，新增数只由真正完成插入的事务报告。"""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    import psycopg
    from app.jobs.store import import_missing_snapshot

    dsn, name = schema
    start = Barrier(2)
    incoming = {"jobs": [source_job("a", "岗位甲"), source_job("b", "岗位乙")]}

    def run():
        """建立独立连接并同步开始导入同一份快照。"""
        with psycopg.connect(dsn, options=f"-csearch_path={name},public -clock_timeout=10s") as connection:
            start.wait(timeout=10)
            return import_missing_snapshot(connection, incoming)

    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = [pool.submit(run) for _ in range(2)]
        assert sorted(f.result(timeout=20) for f in pending) == [(0, 2), (2, 2)]


def test_invalid_missing_job_rolls_back_whole_batch(db):
    """任一新岗的证据损坏时，整批回滚并允许更正后重试。"""
    from app.jobs.store import import_missing_snapshot

    first = source_job("a", "岗位甲")
    bad = source_job("b", "岗位乙")
    bad["requirements"][0]["evidence_quote"] = "不在该岗位原文中"
    with pytest.raises(ValueError, match="原句"):
        import_missing_snapshot(db, {"jobs": [first, bad]})
    assert db.execute("SELECT count(*) FROM jobs").fetchone()[0] == 0
    assert import_missing_snapshot(db, {"jobs": [first]}) == (1, 1)
