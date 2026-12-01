from uuid import uuid4

import pytest


@pytest.fixture
def only_two_jobs(seed_job):
    """建立两个可按届别核实的同方向岗位。"""
    return [seed_job(required_year=2027), seed_job(required_year=2027)]


def test_two_jobs_and_replay(student, only_two_jobs, monkeypatch):
    """候选耗尽按实际数量展示，同一请求复用原推荐。"""
    from tests.model_fixtures import install_models
    install_models(monkeypatch)
    client, cid = student
    base = f"/api/chats/{cid}"
    body = {"request_id": str(uuid4()), "text": "我是2027届会计本科生，只看北京财务岗"}
    response = client.post(base + "/messages", json=body)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["kind"] == "recommendations"
    assert {card["job_id"] for card in result["cards"]} == set(only_two_jobs)
    assert client.post(base + "/messages", json=body).json() == result
    assert len(client.get(base).json()["recommendations"]) == 1


def test_model_failure_reuses_turn(student, monkeypatch):
    """区分服务失败和真正零匹配并保留同一重试轮。"""
    from app import models_api
    from tests.model_fixtures import install_models
    install_models(monkeypatch)
    client, cid = student
    base = f"/api/chats/{cid}"
    body = {"request_id": str(uuid4()), "text": "我是2027届，推荐财务岗"}

    def fail(_):
        """模拟生成检索向量期间断线。"""
        raise models_api.ModelError("timeout")
    with monkeypatch.context() as patch:
        patch.setattr(models_api, "embed", fail)
        reply = client.post(base + "/messages", json=body)
        assert reply.status_code == 503
        assert reply.json()["kind"] == "retryable_error"
    assert client.get(base).json()["profile"]["graduate_class"] == 2027
    assert client.post(base + "/messages", json=body).json()["kind"] == "no_match"
    assert len([m for m in client.get(base).json()["messages"] if m["role"] == "user"]) == 1


def test_recommends_with_text_search_when_embedding_disabled(student, only_two_jobs, monkeypatch):
    """向量模型关闭时仍通过文本召回并核验职责证据。"""
    from app import models_api
    from tests.model_fixtures import install_models

    install_models(monkeypatch)
    monkeypatch.delenv("EMBED_MODEL")

    def unexpected_embed(texts):
        """若文本召回向模型请求向量则测试失败。"""
        raise AssertionError("文本召回不调用向量服务")

    monkeypatch.setattr(models_api, "embed", unexpected_embed)
    client, cid = student
    response = client.post(f"/api/chats/{cid}/messages", json={
        "request_id": str(uuid4()), "text": "我是2027届会计本科生，只看北京财务岗，独立完成对账",
    })
    assert response.status_code == 200
    cards = response.json()["cards"]
    assert {card["job_id"] for card in cards} == set(only_two_jobs)
    assert all(card["matches"][0]["grade"] == "direct" for card in cards)
