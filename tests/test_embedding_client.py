"""验证推荐流程向对话服务和嵌入服务发送的实际 HTTP 请求。"""

import json
from unittest.mock import Mock

import httpx
import pytest

from app import models_api
from app.assistant import graph


@pytest.fixture
def model_requests(monkeypatch):
    """记录测试请求，并通过内存传输返回兼容的模型响应。"""
    monkeypatch.setenv("MODEL_BASE_URL", "https://chat.example/v1")
    monkeypatch.setenv("MODEL_API_KEY", "test-chat-only")
    monkeypatch.setenv("CHAT_MODEL", "test-chat")
    monkeypatch.setenv("EMBED_MODEL", "bge-small-zh-v1.5")
    monkeypatch.delenv("EMBED_BASE_URL", raising=False)
    requests = []

    def respond(request):
        """按请求类型返回结构化对话结果或与输入数目相符的向量。"""
        requests.append(request)
        if request.url.path in {"/v1/chat/completions", "/chat/completions"}:
            return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})
        assert request.url.path == "/v1/embeddings"
        texts = json.loads(request.content)["input"]
        return httpx.Response(200, json={"data": [
            {"index": i, "embedding": [1.0, 0.0]} for i in range(len(texts))
        ]})

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        monkeypatch.setattr(models_api.httpx, "post", client.post)
        yield requests


@pytest.mark.parametrize(("base", "model", "fast_mode"), [
    ("https://api.deepseek.com", "deepseek-flash", True),
    ("https://api.deepseek.com/v1/", "deepseek-flash", True),
    ("https://chat.example/v1", "deepseek-flash", False),
    ("https://api.deepseek.com", "another-model", False),
])
def test_deepseek_flash_structured_request(monkeypatch, model_requests, base, model, fast_mode):
    """核实官方 Flash 请求关闭思考以避免简历超时，其他服务按原协议取 JSON。"""
    monkeypatch.setenv("MODEL_BASE_URL", base)
    monkeypatch.setenv("CHAT_MODEL", model)
    schema = models_api.structured("resume_fields", {})
    assert models_api.model_json([], schema) == {}
    request, = model_requests
    body = json.loads(request.content)
    if fast_mode:
        assert body["thinking"] == {"type": "disabled"}
        assert body["response_format"] == {"type": "json_object"}
        assert body["messages"][0]["role"] == "system"
        assert '"additionalProperties":false' in body["messages"][0]["content"]
    else:
        assert "thinking" not in body
        assert body["response_format"]["json_schema"]["schema"] == schema


@pytest.mark.parametrize("valid_retry", [True, False])
def test_deepseek_retries_invalid_schema_once(monkeypatch, valid_retry):
    """复现简历 JSON 多出标题的故障，验证重试能恢复且两次无效时仍拒绝。"""
    monkeypatch.setenv("MODEL_BASE_URL", "https://api.deepseek.com")
    monkeypatch.setenv("CHAT_MODEL", "deepseek-flash")
    schema = models_api.structured("resume_fields", {"facts": {"type": "array"}})
    messages = models_api.instructions("从简历中提取事实。", {"text": "我是本科生。"})
    sent = []

    def respond(request):
        """模拟官方接口偶发的额外字段，并按次序返回复测结果。"""
        sent.append(json.loads(request.content))
        result = {"facts": [], "title": "模拟简历"}
        if len(sent) == 2 and valid_retry:
            result = {"facts": []}
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(result)}}]})

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        monkeypatch.setattr(models_api.httpx, "post", client.post)
        if valid_retry:
            assert models_api.model_json(messages, schema) == {"facts": []}
        else:
            with pytest.raises(models_api.ModelError):
                models_api.model_json(messages, schema)
    assert len(sent) == 2
    assert all(payload["thinking"] == {"type": "disabled"} for payload in sent)
    for payload in sent:
        assert payload["messages"][1:] == messages[1:]
        assert payload["messages"][0]["content"].startswith(messages[0]["content"])
    assert sent[1]["messages"][0] != sent[0]["messages"][0]


def test_separate_embedding_service_keeps_chat_key_private(monkeypatch, model_requests):
    """启用独立地址时，只有原对话服务能收到对话密钥。"""
    monkeypatch.setenv("EMBED_BASE_URL", "http://embeddings:8080/v1/")
    models_api.embed(["独立完成对账"])
    models_api.model_json([], models_api.structured("answer", {}))
    embedding, chat = model_requests
    assert str(embedding.url) == "http://embeddings:8080/v1/embeddings"
    assert "Authorization" not in embedding.headers
    assert str(chat.url) == "https://chat.example/v1/chat/completions"
    assert chat.headers["Authorization"] == "Bearer test-chat-only"
    assert json.loads(chat.content)["model"] == "test-chat"


def test_separate_embedding_service_can_index_without_chat_url(monkeypatch, model_requests):
    """仅配置独立嵌入地址即可按输入顺序编码多条岗位原文。"""
    monkeypatch.delenv("MODEL_BASE_URL")
    monkeypatch.setenv("EMBED_BASE_URL", "http://embeddings:8080/v1")
    texts = ["财务实习生\n独立完成对账", "材料审计岗\n复核凭证"]
    assert models_api.embed(texts) == [[1.0, 0.0], [1.0, 0.0]]
    assert json.loads(model_requests[0].content) == {"model": "bge-small-zh-v1.5", "input": texts}


def test_shared_endpoint_keeps_existing_embedding_credentials(monkeypatch, model_requests):
    """沿用共享接口时保持原有的地址、鉴权和模型名称。"""
    monkeypatch.setenv("EMBED_MODEL", "legacy-vector")
    models_api.embed(["岗位职责"])
    request, = model_requests
    assert str(request.url) == "https://chat.example/v1/embeddings"
    assert request.headers["Authorization"] == "Bearer test-chat-only"
    assert json.loads(request.content) == {"model": "legacy-vector", "input": ["岗位职责"]}


@pytest.mark.parametrize(("model", "expected_query"), [
    ("bge-small-zh-v1.5", "为这个句子生成表示以用于检索相关文章：财务 独立完成对账"),
    ("BAAI/bge-small-zh-v1.5", "为这个句子生成表示以用于检索相关文章：财务 独立完成对账"),
    ("legacy-vector", "财务 独立完成对账"),
])
def test_retrieval_encodes_query_for_configured_model(monkeypatch, model_requests, model, expected_query):
    """从推荐入口验证中文模型的查询指令及其他模型的原始输入。"""
    monkeypatch.setenv("EMBED_MODEL", model)
    monkeypatch.setattr(graph.search, "search_page", Mock(return_value=[]))
    graph._retrieve({
        "db": Mock(), "turn_id": 1, "question": "帮我找岗位",
        "profile": {"direction": "财务", "experiences": ["独立完成对账"]},
    })
    request, = model_requests
    assert json.loads(request.content) == {"model": model, "input": [expected_query]}
