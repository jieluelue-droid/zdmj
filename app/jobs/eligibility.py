from datetime import datetime
import re

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb


DIRECTION_MATCH_SQL = """
    (cardinality(%(directions)s::text[]) = 0 OR EXISTS (
        SELECT 1 FROM unnest(%(directions)s::text[]) AS term(value)
        WHERE strpos(replace(lower(j.title), '固定收益', '固收'), term.value) > 0
           OR (nullif(j.direction, '') IS NOT NULL AND
               (strpos(replace(lower(j.direction), '固定收益', '固收'), term.value) > 0
                OR strpos(term.value, replace(lower(j.direction), '固定收益', '固收')) > 0))
    ))
"""


def direction_terms(profile: dict) -> list[str]:
    """拆分明确列举的方向并移除岗位类型后缀，保留领域实际名称。"""
    direction = (profile.get("direction") or "").casefold()
    terms = []
    for part in re.split(r"[和与及、，,/]", direction):
        normalized = part.strip().replace("固定收益", "固收").replace("外汇市场", "外汇")
        normalized = re.sub(r"(?:实习岗位|实习职位|实习方向|实习生|实习岗|实习|岗位|职位|方向)$", "", normalized)
        if normalized:
            terms.append(normalized)
    return list(dict.fromkeys(terms))


def assess_job(db, job_id: int, profile: dict, at_time: datetime) -> dict:
    """委托数据库用本岗原文判定指定时刻的报名资格。"""
    return db.execute("SELECT job_decision(%s, %s, %s)",
                      (job_id, Jsonb(profile), at_time)).fetchone()[0]


def pending_jobs(db, profile: dict, checked: set[int], at_time: datetime) -> list[dict]:
    """从方向符合且地点未冲突的岗位按批归集待核实与待补资料项。"""
    params = {"profile": Jsonb(profile), "checked": list(checked), "at_time": at_time,
              "directions": direction_terms(profile)}
    with db.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(
            f"""WITH decisions AS MATERIALIZED (
                   SELECT j.id AS job_id, j.title, j.company_name AS company, j.locations,
                          job_decision(j.id, %(profile)s, %(at_time)s) AS decision
                   FROM jobs AS j
                   WHERE NOT (j.id = ANY(%(checked)s::bigint[]))
                     AND {DIRECTION_MATCH_SQL}
               )
               SELECT * FROM decisions WHERE decision->>'state' IN ('verify_source', 'ask_student')
               ORDER BY (decision->>'state' = 'verify_source') DESC, job_id LIMIT 10""", params,
        ).fetchall()
    return [{"job_id": row["job_id"], "title": row["title"], "company": row["company"],
             "locations": row["locations"], **row["decision"]} for row in rows]
