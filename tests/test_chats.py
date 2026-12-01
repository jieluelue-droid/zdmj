import importlib.util


def test_chat_service_is_available():
    """验证服务包公开会话模块以供网页入口注册。"""
    assert importlib.util.find_spec("app") and importlib.util.find_spec("app.chats")


def test_profile_belongs_to_one_chat(two_users):
    """验证越权读写均失败，同账号不同会话分别保存更正。"""
    first, second = two_users
    cid = first.post("/api/chats").json()["id"]
    base = f"/api/chats/{cid}"
    assert first.patch(base + "/profile", json={"fields": {"major": "会计", "graduate_class": 2027}}).is_success
    assert first.patch(base + "/profile", json={"fields": {"graduate_class": 2026}}).json() == {
        "major": "会计", "graduate_class": 2026,
    }
    assert second.get(base).status_code == 404
    assert second.patch(base + "/profile", json={"fields": {"degree": "本科"}}).status_code == 404
    assert second.get("/api/chats").json() == []
    other = first.post("/api/chats").json()["id"]
    assert first.get(f"/api/chats/{other}").json()["profile"] == {}
    assert first.get(base).json()["profile"]["graduate_class"] == 2026


def test_profile_rejects_invalid_types(student):
    """保持证书、城市和年份的类型，避免坏资料进入资格判定。"""
    client, cid = student
    url = f"/api/chats/{cid}/profile"
    for invalid in [{"graduate_class": True}, {"required_cities": "北京"}, {"admin": True}]:
        assert client.patch(url, json={"fields": invalid}).status_code == 422


def test_internship_fields_require_personal_evidence():
    """学生在读、出勤和办公能力必须有相应陈述，无法由无关经历推断。"""
    from app.assistant.intent import extracted_fields
    text = "我是本科在读，每周可实习五天，熟练使用Office办公软件。"
    facts = [
        {"field": "student_status", "value_json": "true", "quote": "我是本科在读"},
        {"field": "days_per_week", "value_json": "5", "quote": "每周可实习五天"},
        {"field": "office_proficiency", "value_json": "true", "quote": "熟练使用Office办公软件"},
    ]
    assert extracted_fields(facts, text)[0] == {"student_status": True, "days_per_week": 5, "office_proficiency": True}
    facts[-1]["quote"] = "我是本科在读"
    assert "office_proficiency" not in extracted_fields(facts, text)[0]
