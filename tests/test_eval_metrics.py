from uuid import uuid4

from psycopg.types.json import Jsonb


def test_score_counts_unconfirmed_as_an_error():
    """只统计首批前十的唯一命中，并把展示的待核实岗计为误荐。"""
    from scripts.evaluate import score

    assert score([4, 8], {4, 9}, ["eligible", "verify_source"]) == (1, 2, 1)
    assert score([], set(), []) == (0, 0, 0)
    assert score([1] * 10 + [9], {1, 9}, []) == (1, 2, 0)


def test_report_keeps_drafts_and_unreviewed_cards_out_of_human_metrics():
    """旧回合审阅和自动初标无法替代当前展示卡的人工审阅。"""
    from scripts.evaluate import render_report

    run = {"resume_id": "r1", "request_id": "round-new", "kind": "recommendations",
           "cards": [{"job_id": 1, "title": "测试岗"}], "first_job_ids": [1],
           "job_ids_by_source": {"fixture": 1}, "latency_ms": 200.0}
    label = {"resume_id": "r1", "site_job_id": "fixture", "suitable": True,
             "review_status": "agent_draft_pending_human_review"}
    review = {"resume_id": "r1", "site_job_id": "fixture", "qualification_state": "ineligible",
              "request_id": "round-old", "review_status": "human_reviewed",
              "reviewed_by": "测试评审", "reviewed_at": "2026-12-02T09:00:00+08:00"}
    report = render_report([run], [label], [review])
    assert "不适用" in report and "待核实 1 张" in report
    report = render_report([run], [label], [{**review, "request_id": "round-new"}])
    assert "已核误荐 1 张" in report and "待核实 0 张" in report


def test_report_keeps_an_unretrieved_labeled_job_in_the_denominator():
    """人工标为合适但未入库的岗位仍是召回遗漏。"""
    from scripts.evaluate import render_report

    run = {"resume_id": "r1", "request_id": "round-new", "kind": "no_match",
           "first_job_ids": [], "job_ids_by_source": {}}
    label = {"resume_id": "r1", "site_job_id": "uncatalogued", "suitable": True,
             "review_status": "human_reviewed", "reviewed_by": "测试评审",
             "reviewed_at": "2026-12-02T08:00:00+08:00"}
    assert "| r1 | no_match | 0/1 |" in render_report([run], [label], [])


def test_first_batch_is_bound_to_account_chat_and_browser_request(db, two_users):
    """同账号不同请求和其他账号的召回都无法混入当前首批。"""
    from scripts.evaluate import read_first_batch

    first, other = two_users
    user_id = first.get("/api/me").json()["id"]
    other_id = other.get("/api/me").json()["id"]
    first_chat = first.post("/api/chats").json()["id"]
    other_chat = other.post("/api/chats").json()["id"]
    request_id = uuid4()
    for cid, request, batches in (
        (first_chat, uuid4(), [[91]]),
        (first_chat, request_id, [[4, 8], [10]]),
        (other_chat, request_id, [[99]]),
    ):
        turn_id, = db.execute("INSERT INTO turns(chat_id,request_id,question) VALUES (%s,%s,'测试') RETURNING id",
                              (cid, request)).fetchone()
        for ids in batches:
            db.execute("INSERT INTO messages(turn_id,role,content) VALUES (%s,'tool',%s)",
                       (turn_id, Jsonb({"name": "search_page", "result": {"job_ids": ids}})))
    assert read_first_batch(db, user_id, first_chat, request_id) == [4, 8]
    assert read_first_batch(db, user_id, other_chat, request_id) == []
    assert read_first_batch(db, other_id, other_chat, request_id) == [99]
