from uuid import uuid4


def test_second_job_uses_current_year(student, seed_job, monkeypatch):
    """按保存的展示顺序查到第二岗，用新届别复核旧推荐。"""
    from tests.model_fixtures import install_models
    install_models(monkeypatch)
    seed_job(required_year=2027)
    seed_job(required_year=2027)
    client, cid = student
    base = f"/api/chats/{cid}"
    cards = client.post(base + "/messages", json={
        "request_id": str(uuid4()), "text": "我是2027届，想找财务工作",
    }).json()["cards"]
    client.patch(base + "/profile", json={"fields": {"graduate_class": 2026}})
    answer = client.post(base + "/messages", json={
        "request_id": str(uuid4()), "text": "上次第二个岗位我还能报吗？",
    }).json()
    assert answer["job_id"] == cards[1]["job_id"]
    assert answer["eligibility"] == "ineligible"
    assert answer["citations"] and "2027" in answer["text"]
