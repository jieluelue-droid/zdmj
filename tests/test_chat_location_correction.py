import json
from uuid import uuid4

import pytest

from app import models_api
from tests.model_fixtures import install_models


@pytest.mark.parametrize("cancellation", ["不限城市", "我不再只看北京", "我不再限制工作地点"])
def test_text_can_clear_hard_city_and_keep_preference(student, seed_job, db, monkeypatch, cancellation):
    """从真实聊天接口移除旧硬地点，保留上海偏好及取消原句。"""
    beijing = seed_job(title="北京对账岗", city="北京")
    shanghai = seed_job(title="上海对账岗", city="上海")
    install_models(monkeypatch)
    default_model = models_api.model_json

    def city_model(messages, schema):
        """模拟模型只提取上海偏好时仍从学生原句识别限制取消。"""
        result = default_model(messages, schema)
        if schema["title"] != "turn_intent":
            return result
        question = json.loads(messages[-1]["content"])["question"]
        result["facts"] = [
            fact for fact in result["facts"] if fact["field"] not in ("required_cities", "preferred_cities")
        ]
        if cancellation in question:
            field, cities, quote = "preferred_cities", '["上海"]', "上海优先"
        else:
            field, cities, quote = "required_cities", '["北京"]', "只看北京"
        result["facts"].append({"field": field, "value_json": cities, "quote": quote})
        return result

    monkeypatch.setattr(models_api, "model_json", city_model)
    client, cid = student
    chat = f"/api/chats/{cid}"
    first = client.post(chat + "/messages", json={
        "request_id": str(uuid4()), "text": "我是2027届会计本科生，只看北京财务岗，独立完成对账",
    })
    assert {card["job_id"] for card in first.json()["cards"]} == {beijing}
    later = client.post(chat + "/messages", json={
        "request_id": str(uuid4()), "text": f"{cancellation}，上海优先。",
    })
    assert {card["job_id"] for card in later.json()["cards"]} == {beijing, shanghai}
    profile = client.get(chat).json()["profile"]
    assert profile["required_cities"] == []
    assert profile["preferred_cities"] == ["上海"]
    assert profile["graduate_class"] == 2027
    assert profile["experiences"] == ["独立完成对账"]
    fields, extracts = db.execute(
        "SELECT fields, extracts FROM profile_changes WHERE chat_id=%s ORDER BY id DESC LIMIT 1",
        (cid,),
    ).fetchone()
    assert fields["required_cities"] == []
    assert extracts["required_cities"] == cancellation


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("城市不限吗？", {}),
        ("上海优先。", {}),
        ("不限城市，还是只看上海。", {"required_cities": ["上海"]}),
    ],
)
def test_city_cancellation_does_not_remove_unsupported_constraints(text, expected):
    """提问和软偏好不属于取消，之后明确给出的新硬地点仍可生效。"""
    from app.assistant.intent import extracted_fields
    facts = (
        [{"field": "required_cities", "value_json": json.dumps(["上海"]), "quote": "只看上海"}]
        if "只看上海" in text else []
    )
    assert extracted_fields(facts, text)[0] == expected
