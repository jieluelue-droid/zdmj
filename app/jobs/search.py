import argparse
from datetime import datetime
import math
import os
import re

from pgvector import Vector
from pgvector.psycopg import register_vector
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app.jobs.eligibility import DIRECTION_MATCH_SQL, direction_terms
from app.models_api import ModelError, embed


INDEX_BATCH_SIZE = 32
PENDING_INDEX_SQL = """
    SELECT input.job_id, input.text, input.input_hash
    FROM job_embedding_inputs AS input
    LEFT JOIN job_embeddings AS e ON e.job_id = input.job_id AND e.model = %(model)s
    WHERE (e.input_hash IS DISTINCT FROM input.input_hash OR NOT e.ready
           OR (%(dimensions)s::integer IS NOT NULL AND e.dimensions <> %(dimensions)s))
      AND (%(profile)s::jsonb IS NULL OR
           job_decision(input.job_id, %(profile)s, %(at_time)s)->>'state' = 'eligible')
      AND NOT (input.job_id = ANY(%(seen)s::bigint[]))
    ORDER BY input.job_id
    LIMIT %(batch)s
"""
CANDIDATE_RESULT_SQL = """
    SELECT j.id AS job_id, j.title, j.company_name AS company, j.locations,
        COALESCE((SELECT jsonb_agg(jsonb_build_object('source_id', duty.source_id, 'text', duty.text)
                                  ORDER BY duty.source_id, duty.position)
                  FROM current_job_duties AS duty WHERE duty.job_id = j.id), '[]'::jsonb) AS duties,
        selected.decision->'evidence' AS eligibility_evidence,
        COALESCE(j.deadline_raw, j.deadline_on::text,
                CASE WHEN j.deadline_kind = 'no_fixed' THEN '无固定截止日期' END) AS deadline_label,
        src.source_page_url AS source_url, j.apply_url,
        to_char(j.status_checked_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"') AS status_checked_at,
        job_preferred_hits(j.id, %(profile)s, %(at_time)s) AS preferred_hits
    FROM selected JOIN jobs AS j ON j.id = selected.id
    LEFT JOIN job_sources AS src ON src.job_id = j.id AND src.id = j.status_source_id
    ORDER BY selected.position
"""


def embeddings_enabled() -> bool:
    """根据嵌入模型配置选择向量检索或数据库文本检索。"""
    return bool(os.environ.get("EMBED_MODEL", "").strip())


def _model_name():
    """读取本次查询和岗位索引共同使用的嵌入模型。"""
    model = os.environ.get("EMBED_MODEL", "").strip()
    if not model:
        raise ModelError("缺少 EMBED_MODEL 配置")
    return model


def _validated_vector(values: list[float], dimensions=None):
    """验证维度与有限数值并构建 pgvector 的参数对象。"""
    if dimensions is not None and len(values) != dimensions:
        raise ModelError("模型返回向量的维数与查询不一致")
    if not values or not all(map(math.isfinite, values)) or not any(values):
        raise ModelError("模型返回了不可检索的向量")
    return Vector(values)


def _write_index_batch(db, model, pending, vectors, dimensions):
    """仅在输入摘要仍一致时原子替换向量，规避并发采集写入。"""
    if len(vectors) != len(pending):
        raise ModelError("模型返回向量数与待索引岗位数不一致")
    checked_vectors = [
        _validated_vector(vector, dimensions if dimensions is not None else len(vectors[0]))
        for vector in vectors
    ]
    count = 0
    with db.transaction():
        for (job_id, _, expected_hash), vector in zip(pending, checked_vectors, strict=True):
            db.execute("SELECT id FROM jobs WHERE id = %s FOR UPDATE", (job_id,)).fetchone()
            result = db.execute(
                """INSERT INTO job_embeddings (job_id, model, input_hash, embedding)
                   SELECT job_id, %s, input_hash, %s
                   FROM job_embedding_inputs WHERE job_id = %s AND input_hash = %s
                   ON CONFLICT (job_id, model) DO UPDATE SET
                       input_hash = EXCLUDED.input_hash, embedding = EXCLUDED.embedding,
                       ready = true, indexed_at = now()
                   WHERE NOT job_embeddings.ready
                      OR job_embeddings.input_hash IS DISTINCT FROM EXCLUDED.input_hash
                      OR job_embeddings.dimensions <> vector_dims(EXCLUDED.embedding)""",
                (model, vector, job_id, expected_hash),
            )
            count += result.rowcount
    return count


def _index(db, model, *, profile=None, at_time=None, dimensions=None, seen=()):
    """按批计算待更新索引，遇同一岗位反复并发写入时请调用方重试。"""
    params = {"model": model, "dimensions": dimensions, "profile": Jsonb(profile) if profile is not None else None,
              "at_time": at_time, "seen": list(seen), "batch": INDEX_BATCH_SIZE}
    count = 0
    previous_jobs = []
    while pending := db.execute(PENDING_INDEX_SQL, params).fetchall():
        job_ids = [row[0] for row in pending]
        if job_ids == previous_jobs:
            raise ModelError("索引期间岗位资料已更新，请重试")
        previous_jobs = job_ids
        count += _write_index_batch(db, model, pending, embed([row[1] for row in pending]), dimensions)
    return count


def index_pending(db) -> int:
    """生成或重算当前模型存在缺口的岗位向量。"""
    model = _model_name()
    register_vector(db)
    return _index(db, model)


def search_page(db, profile: dict, vector: list[float], seen: set[int], at_time: datetime) -> list[dict]:
    """先补全合格岗位的索引，再返回一批去重候选及其同岗证据。"""
    model = _model_name()
    query_vector = _validated_vector(vector)
    register_vector(db)
    _index(db, model, profile=profile, at_time=at_time, dimensions=len(vector), seen=seen)
    params = {"profile": Jsonb(profile), "at_time": at_time, "seen": list(seen),
              "model": model, "dimensions": len(vector), "vector": query_vector}
    complete, candidates = db.execute(
        f"""WITH decisions AS MATERIALIZED (
               SELECT j.id, job_decision(j.id, %(profile)s, %(at_time)s) AS decision
               FROM jobs AS j WHERE NOT (j.id = ANY(%(seen)s::bigint[]))
           ), eligible AS MATERIALIZED (
               SELECT d.id, d.decision, e.embedding
               FROM decisions AS d
               JOIN job_embedding_inputs AS input ON input.job_id = d.id
               LEFT JOIN job_embeddings AS e ON e.job_id = d.id AND e.model = %(model)s
                    AND e.ready AND e.input_hash = input.input_hash AND e.dimensions = %(dimensions)s
               WHERE d.decision->>'state' = 'eligible'
           ), selected AS MATERIALIZED (
               SELECT id, decision, row_number() OVER (ORDER BY embedding <=> %(vector)s, id) AS position
               FROM eligible WHERE embedding IS NOT NULL ORDER BY position LIMIT 10
           ), results AS (
               {CANDIDATE_RESULT_SQL}
           )
           SELECT NOT EXISTS (SELECT 1 FROM eligible WHERE embedding IS NULL),
                  COALESCE((SELECT jsonb_agg(to_jsonb(results)) FROM results), '[]'::jsonb)""",
        params,
    ).fetchone()
    if not complete:
        raise ModelError("检索时岗位索引已变化，请重试")
    return candidates


def _text_terms(query: str) -> list[str]:
    """提取可跨简历措辞匹配的中文相邻字及英文词。"""
    terms = []
    for token in re.findall(r"[\u3400-\u9fff]+|[a-z0-9]+", query.casefold()):
        if "\u3400" <= token[0] <= "\u9fff":
            terms.extend(token[index:index + 2] for index in range(max(len(token) - 1, 1)))
        elif len(token) > 1:
            terms.append(token)
    return list(dict.fromkeys(terms))


def search_text_page(db, profile: dict, query: str, seen: set[int], at_time: datetime) -> list[dict]:
    """先判报名资格和方向，再按实际岗位文本和偏好取最多十条。"""
    params = {
        "profile": Jsonb(profile), "at_time": at_time, "seen": list(seen),
        "directions": direction_terms(profile), "terms": _text_terms(query),
    }
    with db.cursor(row_factory=dict_row) as cursor:
        return cursor.execute(
            f"""WITH decisions AS MATERIALIZED (
                    SELECT j.id, job_decision(j.id, %(profile)s, %(at_time)s) AS decision
                    FROM jobs AS j
                    WHERE NOT (j.id = ANY(%(seen)s::bigint[]))
                      AND {DIRECTION_MATCH_SQL}
                ), ranked AS (
                    SELECT d.id, d.decision, job_preferred_hits(d.id, %(profile)s, %(at_time)s) AS preferred,
                        (SELECT count(*) FROM unnest(%(terms)s::text[]) AS term(value)
                         WHERE strpos(lower(input.text), term.value) > 0) AS hits
                    FROM decisions AS d JOIN job_embedding_inputs AS input ON input.job_id = d.id
                    WHERE d.decision->>'state' = 'eligible'
                ), selected AS MATERIALIZED (
                    SELECT id, decision, row_number() OVER (ORDER BY hits DESC, preferred DESC, id) AS position
                    FROM ranked ORDER BY position LIMIT 10
                )
                {CANDIDATE_RESULT_SQL}""", params,
        ).fetchall()


def main():
    """在命令行补齐配置模型的岗位向量。"""
    from app.db import connect

    parser = argparse.ArgumentParser(description="生成岗位向量")
    parser.add_argument("command", choices=("index",))
    parser.parse_args()
    if not embeddings_enabled():
        print("未配置 EMBED_MODEL，跳过向量索引。")
        return
    with connect() as db:
        count = index_pending(db)
    print(f"更新 {count} 个岗位向量")


if __name__ == "__main__":
    main()
