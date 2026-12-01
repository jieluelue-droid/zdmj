from datetime import datetime, timedelta, timezone

import pytest


INSTANT = datetime(2026, 12, 2, tzinfo=timezone.utc)


def test_graduation_rule(db, seed_job):
    """同一届别条款分别产生追问、硬冲突及带原句的合格结果。"""
    from app.jobs.eligibility import assess_job

    job = seed_job(required_year=2027)
    assert assess_job(db, job, {}, INSTANT)["missing_fields"] == ["graduate_class"]
    assert assess_job(db, job, {"graduate_class": 2026}, INSTANT)["state"] == "ineligible"
    result = assess_job(db, job, {"graduate_class": 2027}, INSTANT)
    assert result["state"] == "eligible"
    assert {entry["quote"] for entry in result["evidence"]} == {"仅限2027届", "报名已开放"}
    owned_sources = db.execute("SELECT id FROM job_sources WHERE job_id = %s", (job,)).fetchall()
    assert {entry["source_id"] for entry in result["evidence"]} == {owned_sources[0][0]}


@pytest.mark.parametrize(("overrides", "profile", "state"), [
    ({"application_status": "unknown"}, {"graduate_class": 2027}, "verify_source"),
    ({"application_status": "upcoming"}, {"graduate_class": 2027}, "ineligible"),
    ({"requirements_reviewed_at": None}, {}, "verify_source"),
    ({"deadline_kind": "no_fixed", "status_checked_at": "2026-12-01T12:00:00+00:00"},
     {"graduate_class": 2027}, "eligible"),
    ({"city": "上海市"}, {"required_cities": ["北京"], "graduate_class": 2027}, "ineligible"),
    ({"city": "上海市"}, {"preferred_cities": ["北京"], "graduate_class": 2027}, "eligible"),
])
def test_status_review_and_city_boundaries(db, seed_job, overrides, profile, state):
    """截止类型、完整审阅与硬性城市要求共同决定报名资格。"""
    from app.jobs.eligibility import assess_job

    assert assess_job(db, seed_job(**overrides), profile, INSTANT)["state"] == state


def test_date_and_exact_deadlines_use_the_announcement_clock(db, seed_job):
    """日期截止当天仍可报名，次日零点后及精确时刻后分别排除。"""
    from app.jobs.eligibility import assess_job

    date_only = seed_job(deadline_on="2026-12-02")
    exact = seed_job(deadline_on="2026-12-02", deadline_at="2026-12-02T12:00:00+08:00")
    unknown_tz = seed_job(deadline_on="2026-12-02", deadline_timezone=None)
    student = {"graduate_class": 2027}
    assert assess_job(db, date_only, student, INSTANT)["state"] == "eligible"
    assert assess_job(db, unknown_tz, student, datetime(2026, 12, 2, 12, tzinfo=timezone.utc))["state"] == "verify_source"
    assert assess_job(db, date_only, student, datetime(2026, 12, 2, 16, tzinfo=timezone.utc))["state"] == "ineligible"
    assert assess_job(db, exact, student, datetime(2026, 12, 2, 4, tzinfo=timezone.utc))["state"] == "ineligible"


def test_open_evidence_without_fixed_deadline_expires_after_24_hours(db, seed_job):
    """到达开放证据有效期时转为待核实，并保留已知硬性冲突。"""
    from app.jobs.eligibility import assess_job

    checked = INSTANT - timedelta(hours=24)
    job = seed_job(deadline_kind="no_fixed", fetched_at=checked.isoformat(), status_checked_at=checked.isoformat())
    assert assess_job(db, job, {"graduate_class": 2027}, INSTANT - timedelta(seconds=1))["state"] == "eligible"
    assert assess_job(db, job, {"graduate_class": 2027}, INSTANT)["state"] == "verify_source"
    assert assess_job(db, job, {"graduate_class": 2026}, INSTANT)["state"] == "ineligible"


def test_certificate_and_degree_rules(db, seed_job):
    """证书缺分数时追问，明确学历不足时先排除。"""
    from app.jobs.eligibility import assess_job

    job = seed_job(required_year=None, requirements=[
        {"kind": "degree", "operator": "at_least", "operand": "本科", "evidence_quote": "本科及以上"},
        {"kind": "certificates", "field_key": "CET-6", "operator": "at_least", "operand": 425,
         "evidence_quote": "CET-6需425分"},
    ])
    assert assess_job(db, job, {"degree": "硕士"}, INSTANT)["missing_fields"] == ["certificates"]
    assert assess_job(db, job, {"degree": "专科"}, INSTANT)["state"] == "ineligible"
    assert assess_job(db, job, {"degree": "硕士", "certificates": {"CET-6": 450}}, INSTANT)["state"] == "eligible"


def test_pending_jobs_keep_verified_constraints_and_prioritize_source(db, seed_job):
    """待核实候选按批去重，只考虑方向匹配且地点未冲突的岗位。"""
    from app.jobs.eligibility import pending_jobs

    ambiguous = seed_job(direction="财务管理", requirements=[
        {"kind": "major", "operator": "one_of", "operand": ["经济学类"], "evidence_quote": "仅经济学类"},
    ])
    needs_student = seed_job(direction="财务审计")
    seed_job(city="上海")
    seed_job(direction="机械", title="机械岗")
    pending = pending_jobs(db, {"required_cities": ["北京市"], "direction": "财务实习"}, set(), INSTANT)
    assert [(item["job_id"], item["state"]) for item in pending] == [
        (ambiguous, "verify_source"), (needs_student, "ask_student"),
    ]
    assert pending[0]["evidence"] and pending[1]["missing_fields"] == ["graduate_class"]
    assert [item["job_id"] for item in pending_jobs(
        db, {"direction": "财务", "required_cities": ["北京"]}, {ambiguous}, INSTANT,
    )] == [needs_student]


def test_internship_conditions_preserve_explicit_student_answers(db, seed_job):
    """在读、出勤、办公技能和按公告原句自评都需要学生明确确认。"""
    from app.jobs.eligibility import assess_job

    self_assessment = "具有良好的沟通协作能力。"
    job = seed_job(required_year=None, requirements=[
        {"kind": "student_status", "operator": "eq", "operand": True, "evidence_quote": "本科及以上学历在读"},
        {"kind": "days_per_week", "operator": "one_of", "operand": [4, 5], "evidence_quote": "每周4-5天出勤"},
        {"kind": "office_proficiency", "operator": "eq", "operand": True, "evidence_quote": "熟练使用Office办公软件"},
        {"kind": "self_assessments", "field_key": self_assessment, "operator": "eq", "operand": True,
         "evidence_quote": self_assessment},
    ])
    assert assess_job(db, job, {}, INSTANT)["missing_fields"] == [
        "student_status", "days_per_week", "office_proficiency", "self_assessments",
    ]
    profile = {
        "student_status": True, "days_per_week": 5, "office_proficiency": True,
        "self_assessments": {self_assessment: True},
    }
    assert assess_job(db, job, profile, INSTANT)["state"] == "eligible"
    assert assess_job(db, job, {**profile, "days_per_week": 3}, INSTANT)["state"] == "ineligible"
    assert assess_job(db, job, {**profile, "student_status": False}, INSTANT)["state"] == "ineligible"
