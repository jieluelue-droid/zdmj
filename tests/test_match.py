import pytest


def test_invented_experience_is_not_support():
    """杜绝模型用学生没说过的经历为职责背书。"""
    from app.assistant.match import grade_with_evidence
    assert grade_with_evidence("独立完成对账", ["整理材料交主管对账"], "独立完成对账",
                               "我独立完成对账", "direct") == "insufficient"


def test_one_call_and_wrong_source(monkeypatch):
    """十岗只调用一次模型，来源串岗、缺失职责均退为证据不足。"""
    from app import models_api
    from app.assistant.match import compare_batch
    calls = []

    def respond(messages, schema):
        """构造同一批中正确和串岗的可定位证据。"""
        calls.append(messages)
        return {"jobs": [{"job_id": i, "direction_fit": True, "matches": [
            {"source_id": 1, "duty_quote": "独立完成对账", "experience_quote": "整理材料交主管对账",
             "grade": "partial", "gap": "缺独立负责证据"}]} for i in range(1, 11)]}
    monkeypatch.setattr(models_api, "model_json", respond)
    jobs = [{"job_id": i, "title": "财务", "duties": [{"source_id": i, "text": "独立完成对账"}]}
            for i in range(1, 11)]
    result = compare_batch({"experiences": ["整理材料交主管对账"]}, jobs)
    assert len(calls) == 1
    assert result[0]["matches"][0]["grade"] == "partial"
    assert all(row["matches"][0]["grade"] == "insufficient" for row in result[1:])


def test_missing_model_configuration_is_explicit(monkeypatch):
    """未配置真实模型时必须可辨识地失败。"""
    from app import models_api
    monkeypatch.delenv("MODEL_BASE_URL", raising=False)
    monkeypatch.delenv("EMBED_BASE_URL", raising=False)
    with pytest.raises(models_api.ModelError):
        models_api.embed(["财务"])


def test_valid_json_with_wrong_shape_is_retryable(monkeypatch):
    """供应商即使返回合法 JSON，字段结构错误也应允许整轮重试。"""
    from app import models_api

    def bad_output(endpoint, model_variable, body):
        """构造忽略 schema 的兼容服务响应。"""
        return {"choices": [{"message": {"content": "{\"jobs\":\"invalid\"}"}}]}
    monkeypatch.setattr(models_api, "_request", bad_output)
    with pytest.raises(models_api.ModelError):
        models_api.model_json([], models_api.structured("jobs", {"jobs": {"type": "array"}}))
