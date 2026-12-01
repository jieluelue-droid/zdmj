def test_roll_forward_once():
    """预算充足时保留原文，超限时只处理前四轮中未覆盖的轮。"""
    from app.assistant.context import turns_to_compact
    turns = list(range(1, 9))
    assert turns_to_compact(turns, 2, False) == []
    assert turns_to_compact(turns, 2, True) == [3, 4]
    assert turns_to_compact(turns, 4, True) == []


def test_bounded_context_keeps_recent_tools_and_old_job_order(student, db, monkeypatch, seed_job):
    """真实对话使旧推荐进入摘要后，最近四轮仍完整，旧岗位按新年份重判。"""
    import json
    from uuid import UUID, uuid4
    from app.assistant.context import build_context
    from tests.model_fixtures import install_models
    install_models(monkeypatch)
    client, cid = student
    base = f"/api/chats/{cid}"
    seed_job(required_year=2027)
    seed_job(required_year=2027)
    result = client.post(base + "/messages", json={
        "request_id": str(uuid4()), "text": "我是2027届，推荐财务岗",
    }).json()
    rec_id, target = result["recommendation_id"], result["cards"][1]["job_id"]
    for i in range(7):
        reply = client.post(base + "/messages", json={
            "request_id": str(uuid4()), "text": f"上次第二个岗位还能报吗？第{i + 1}轮。" + "补充说明" * 80,
        })
        assert reply.is_success
    uid = db.execute("SELECT user_id FROM chats WHERE id=%s", (cid,)).fetchone()[0]
    high = build_context(db, uid, UUID(cid), "继续", [], 100000)
    assert not db.execute("SELECT covered_through FROM chats WHERE id=%s", (cid,)).fetchone()[0]
    messages = [json.loads(m["content"]) for m in high[:-1]]
    recent = sorted({m["turn_id"] for m in messages})[-4:]
    recent_entries = [m for m in messages if m["turn_id"] in recent]
    # 按真实消息大小选择只容纳最近四轮的窗口；预算保留默认 2048 个 token。
    recent_bytes = sum(len(m["content"].encode("utf8")) + 4 for m in high[:-1]
                       if json.loads(m["content"])["turn_id"] in recent)
    compact = build_context(db, uid, UUID(cid), "继续", [], recent_bytes + 2600)
    assert [json.loads(m["content"]) for m in compact[1:-1]] == recent_entries
    assert db.execute("SELECT covered_through FROM chats WHERE id=%s", (cid,)).fetchone()[0] == recent[0] - 1
    client.patch(base + "/profile", json={"fields": {"graduate_class": 2026}})
    answer = client.post(base + "/messages", json={"request_id": str(uuid4()), "text": "上次第二个岗位还能报吗？"}).json()
    assert (answer["recommendation_id"], answer["job_id"], answer["eligibility"]) == (rec_id, target, "ineligible")
