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
    try:
        response = httpx.post(f"{base}/{endpoint}", json={"model": model, **body},
                              headers=headers, timeout=45)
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


def _validated_reply(data, schema: dict) -> dict:
    """解析回复并校验所有字段，只有符合约定的对象才能进入业务流程。"""
    try:
        content = data["choices"][0]["message"]["content"]
        result = json.loads(content)
        if not isinstance(result, dict):
            raise ValueError("需要 JSON 对象")
        Draft202012Validator(schema).validate(result)
        return result
    except (KeyError, IndexError, ValueError, TypeError, ValidationError) as error:
        raise ModelError("模型返回了无效的结构化结果") from error


def model_json(messages: list[dict], schema: dict) -> dict:
    """按供应商支持的 JSON 协议请求对象，并校验所有返回字段。"""
    flash = (os.getenv("CHAT_MODEL") == "deepseek-flash"
             and urlsplit(os.getenv("MODEL_BASE_URL", "").strip()).hostname == "api.deepseek.com")
    if not flash:
        data = _request("chat/completions", "CHAT_MODEL", {
            "messages": messages, "response_format": {"type": "json_schema", "json_schema": {
                "name": schema.get("title", "result"), "strict": True, "schema": schema,
            }},
        })
        return _validated_reply(data, schema)

    # 官方 JSON 模式由系统消息规定输出结构，重试时保留最后一条学生问题。
    turns = list(messages)
    system = turns.pop(0)["content"] if turns and turns[0]["role"] == "system" else ""
    schema_text = json.dumps(schema, ensure_ascii=False, separators=(",", ":"))
    instruction = (system + "\n\n输出符合下列 JSON Schema 的单个 JSON 对象实例。"
                   "完整填写必填字段，每层仅返回定义的属性并遵守类型和枚举。\n" + schema_text)
    body = {"thinking": {"type": "disabled"}, "response_format": {"type": "json_object"},
            "messages": [{"role": "system", "content": instruction}, *turns]}
    data = _request("chat/completions", "CHAT_MODEL", body)
    try:
        return _validated_reply(data, schema)
    except ModelError as error:
        hint = "上次输出格式错误，请依据上述结构重新生成完整的 JSON 对象。"
        if isinstance(error.__cause__, ValidationError):
            hint += f"请核对 {error.__cause__.json_path} 的 {error.__cause__.validator} 约束。"
        body["messages"][0] = {"role": "system", "content": instruction + "\n" + hint}
    return _validated_reply(_request("chat/completions", "CHAT_MODEL", body), schema)


def structured(name, properties):
    """构造严格模式可接受的对象定义，所有字段必须存在。"""
    return {"title": name, "type": "object", "properties": properties,
            "required": list(properties), "additionalProperties": False}


def instructions(prompt, payload):
    """分开系统指令和用户或公告提供的数据。"""
    return [{"role": "system", "content": prompt},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False, default=str)}]
