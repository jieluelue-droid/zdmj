from datetime import datetime

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb


def assess_job(db, job_id: int, profile: dict, at_time: datetime) -> dict:
    """委托数据库用本岗原文判定指定时刻的报名资格。"""
    return db.execute("SELECT job_decision(%s, %s, %s)",
                      (job_id, Jsonb(profile), at_time)).fetchone()[0]


def pending_jobs(db, profile: dict, checked: set[int], at_time: datetime) -> list[dict]:
    """从方向符合且地点未冲突的岗位按批归集待核实与待补资料项。"""
    params = {"profile": Jsonb(profile), "checked": list(checked), "at_time": at_time,
              "direction": (profile.get("direction") or "").strip()}
    with db.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(
            """WITH decisions AS MATERIALIZED (
                   SELECT j.id AS job_id, j.title, j.company_name AS company, j.locations,
                          job_decision(j.id, %(profile)s, %(at_time)s) AS decision
                   FROM jobs AS j
                   WHERE NOT (j.id = ANY(%(checked)s::bigint[]))
                     AND (%(direction)s = '' OR strpos(lower(j.title), lower(%(direction)s)) > 0
                          OR (nullif(j.direction, '') IS NOT NULL AND
                              (strpos(lower(j.direction), lower(%(direction)s)) > 0
                               OR strpos(lower(%(direction)s), lower(j.direction)) > 0)))
               )
               SELECT * FROM decisions WHERE decision->>'state' IN ('verify_source', 'ask_student')
               ORDER BY (decision->>'state' = 'verify_source') DESC, job_id LIMIT 10""", params,
        ).fetchall()
    return [{"job_id": row["job_id"], "title": row["title"], "company": row["company"],
             "locations": row["locations"], **row["decision"]} for row in rows]
