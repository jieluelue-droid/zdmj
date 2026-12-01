from datetime import datetime, timezone

import pytest


INSTANT = datetime(2026, 12, 2, tzinfo=timezone.utc)
PROFILE = {"graduate_class": 2027, "direction": "财务"}


def test_missing_embedding_configuration_cannot_claim_zero_matches(monkeypatch):
    """查询没有配置向量模型时返回可重试错误。"""
    from app.jobs.search import search_page
    from app.models_api import ModelError

    monkeypatch.delenv("EMBED_MODEL", raising=False)
    with pytest.raises(ModelError):
        search_page(None, PROFILE, [1.0, 0.0], set(), INSTANT)


@pytest.fixture
def indexed_pool(db, seed_job, monkeypatch):
    """创建足够分两页的真实 pgvector 记录和一条更相似的过期岗位。"""
    monkeypatch.setenv("EMBED_MODEL", "indexed-fixture")
    jobs = [seed_job() for _ in range(12)]
    closed = seed_job(deadline_on="2026-11-25")
    for job_id in [*jobs, closed]:
        vector = "[1,0]" if job_id == closed else "[0.8,0.2]"
        db.execute(
            """INSERT INTO job_embeddings (job_id, model, input_hash, embedding)
               SELECT job_id, 'indexed-fixture', input_hash, %s::vector
               FROM job_embedding_inputs WHERE job_id = %s""", (vector, job_id),
        )
    return PROFILE, [1.0, 0.0], INSTANT, closed


def test_bounded_disjoint_pages(db, indexed_pool):
    """从已核实的岗位库取两批互不重复的向量结果。"""
    from app.jobs.search import search_page

    profile, query, instant, closed = indexed_pool
    first = search_page(db, profile, query, set(), instant)
    seen = {row["job_id"] for row in first}
    second = search_page(db, profile, query, seen, instant)
    assert len(first) == len(seen) == 10
    assert len(second) == 2
    assert seen.isdisjoint(row["job_id"] for row in second)
    assert closed not in seen | {row["job_id"] for row in second}
    assert all(row["duties"][0]["text"] == "独立完成对账" for row in first)
    assert all(row["eligibility_evidence"] for row in first)


def test_index_changed_duties_and_retry_after_embed_failure(db, seed_job, monkeypatch):
    """只重算职责修改的岗位，模型暂时失败时保留可重试状态。"""
    from app.jobs import search
    from app.models_api import ModelError

    monkeypatch.setenv("EMBED_MODEL", "indexed-fixture")
    # 为本轮每条输入返回可重复的测试向量。
    monkeypatch.setattr(search, "embed", lambda texts: [[1.0, 0.5] for _ in texts])
    changed = seed_job()
    unchanged = seed_job()
    assert search.index_pending(db) == 2
    assert search.index_pending(db) == 0
    db.execute(
        """UPDATE job_sources SET duties = '["复核会计凭证"]'::jsonb,
           raw_text = raw_text || E'\\n复核会计凭证' WHERE job_id = %s""", (changed,),
    )

    def fail_embedding(texts):
        """模拟向量模型暂时不可用。"""
        raise ModelError("临时失败")

    monkeypatch.setattr(search, "embed", fail_embedding)
    with pytest.raises(ModelError, match="临时失败"):
        search.search_page(db, PROFILE, [1.0, 0.0], set(), INSTANT)
    # 为本轮每条输入返回可重复的测试向量。
    monkeypatch.setattr(search, "embed", lambda texts: [[1.0, 0.5] for _ in texts])
    assert search.index_pending(db) == 1
    result = search.search_page(db, PROFILE, [1.0, 0.0], set(), INSTANT)
    assert {row["job_id"]: row["duties"][0]["text"] for row in result} == {
        changed: "复核会计凭证", unchanged: "独立完成对账",
    }


def test_text_retrieval_ranks_real_duties_and_keeps_eligibility(db, seed_job):
    """文本查询分页去重，并在排序前排除地点、资格和方向冲突。"""
    from app.jobs.search import search_text_page

    ordinary = [seed_job(direction="财务核算", duty="整理日常文档") for _ in range(10)]
    preferred = seed_job(direction="财务审计", duty="独立完成月末对账")
    seed_job(direction="财务审计", required_year=2026, duty="独立完成月末对账")
    seed_job(direction="财务审计", city="上海", duty="独立完成月末对账")
    seed_job(direction="机械", title="机械测试岗")
    filters = {**PROFILE, "direction": "财务实习", "required_cities": ["北京"]}
    first = search_text_page(db, filters, "财务 独立完成月末对账", set(), INSTANT)
    ids = [row["job_id"] for row in first]
    assert len(ids) == 10 and ids[0] == preferred
    second = search_text_page(db, filters, "财务 独立完成月末对账", set(ids), INSTANT)
    assert len(second) == 1
    assert set(ids) | {second[0]["job_id"]} == {*ordinary, preferred}
