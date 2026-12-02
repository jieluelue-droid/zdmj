"""OpenAI 兼容的嵌入与结构化对话接口。"""

import json
import math
import os
from urllib.parse import urlsplit

import httpx
from jsonschema import Draft202012Validator, ValidationError


class ModelError(RuntimeError):
    """模型配置、传输或结构错误，可由调用方重试。"""


def _request(endpoint, model_variable, body):
    """向配置的模型服务发送请求，隐藏凭据及简历原文。"""
    base_variable = "MODEL_BASE_URL"
    if model_variable == "EMBED_MODEL" and os.environ.get("EMBED_BASE_URL", "").strip():
        base_variable = "EMBED_BASE_URL"
    base = os.environ.get(base_variable, "").strip().rstrip("/")
    model = os.environ.get(model_variable)
    if not base or not model:
        raise ModelError(f"缺少 {base_variable} 或 {model_variable}")
    headers = {}
    if base_variable == "MODEL_BASE_URL" and (key := os.environ.get("MODEL_API_KEY")):
        headers["Authorization"] = f"Bearer {key}"
    payload = {"model": model, **body}
    if endpoint == "chat/completions" and model == "deepseek-flash" and urlsplit(base).hostname == "api.deepseek.com":
        # 结构化任务使用非思考模式，避免完整简历在等待 JSON 时超时。
        payload["thinking"] = {"type": "disabled"}
    try:
        response = httpx.post(f"{base}/{endpoint}", json=payload, headers=headers, timeout=45)
        response.raise_for_status()
        return response.json()
    except (httpx.HTTPError, ValueError) as error:
        raise ModelError("模型服务请求失败") from error


def embed(texts: list[str]) -> list[list[float]]:
    """按原输入顺序返回同维、有限且可进行余弦检索的向量。"""
    if not texts:
        return []
    data = _request("embeddings", "EMBED_MODEL", {"input": texts})
    try:
        # 按模型返回的序号恢复每条输入所对应的向量。
        rows = sorted(data["data"], key=lambda row: row["index"])
        if [row["index"] for row in rows] != list(range(len(texts))):
            raise ValueError("向量数量有误")
        vectors = [[float(x) for x in row["embedding"]] for row in rows]
        if any(len(v) != len(vectors[0]) or not any(v) or not all(map(math.isfinite, v)) for v in vectors):
            raise ValueError("向量不可用")
        return vectors
    except (IndexError, KeyError, ValueError, TypeError, OverflowError) as error:
        raise ModelError("模型返回了无效向量") from error


def embed_query(text: str) -> list[float]:
    """按模型要求为检索查询添加指令，再生成与岗位索引同空间的向量。"""
    model = os.environ.get("EMBED_MODEL", "").strip().casefold()
    if model in {"bge-small-zh-v1.5", "baai/bge-small-zh-v1.5"}:
        text = "为这个句子生成表示以用于检索相关文章：" + text
    return embed([text])[0]


def model_json(messages: list[dict], schema: dict) -> dict:
    """要求模型按照给定 JSON Schema 生成可解析对象。"""
    data = _request("chat/completions", "CHAT_MODEL", {
        "messages": messages,
        "response_format": {"type": "json_schema", "json_schema": {
            "name": schema.get("title", "result"), "strict": True, "schema": schema,
        }},
    })
    try:
        content = data["choices"][0]["message"]["content"]
        result = json.loads(content)
        if not isinstance(result, dict):
            raise ValueError("需要 JSON 对象")
        Draft202012Validator(schema).validate(result)
        return result
    except (KeyError, IndexError, ValueError, TypeError, ValidationError) as error:
        raise ModelError("模型返回了无效的结构化结果") from error


def structured(name, properties):
    """构造严格模式可接受的对象定义，所有字段必须存在。"""
    return {"title": name, "type": "object", "properties": properties,
            "required": list(properties), "additionalProperties": False}


def instructions(prompt, payload):
    """分开系统指令和用户或公告提供的数据。"""
    return [{"role": "system", "content": prompt},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False, default=str)}]
