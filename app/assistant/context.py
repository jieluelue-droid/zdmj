import json
import os
from functools import lru_cache
from uuid import UUID

from app import models_api
from app.chats import owned_chat
from app.models_api import structured

SUMMARY = structured("rolling_summary", {"summary": {"type": "string"}})


def turns_to_compact(turn_ids: list[int], covered_through: int, over_budget: bool) -> list[int]:
    """超预算时选取最近四轮之前尚未被摘要覆盖的完整轮。"""
    return [n for n in turn_ids[:-4] if n > covered_through] if over_budget else []


def _encoded(value):
    """紧凑编码对话 JSON，保留中文原句供模型比对。"""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


@lru_cache(maxsize=4)
def _tokenizer(name):
    """优先使用本机已缓存的模型词表，离线环境采用字节保守估算。"""
    # tiktoken 首次载入可能在线下载词表，只在明确配置本地缓存时使用。
    if not os.environ.get("TIKTOKEN_CACHE_DIR"):
        return None
    import tiktoken
    try:
        return tiktoken.encoding_for_model(name)
    except (KeyError, OSError, ValueError):
        return None


def _tokens(messages):
    """计入每条消息框架及正文，缺本地词表时以 UTF-8 字节作上界。"""
    encoder = _tokenizer(os.getenv("CHAT_MODEL", ""))
    if encoder:
        return sum(4 + len(encoder.encode(m["content"], disallowed_special=())) for m in messages) + 3
    return sum(4 + len(m["content"].encode("utf-8")) for m in messages) + 3


def _history_messages(turns):
    """按轮次将用户、工具及助手数据转为合法的模型历史消息。"""
    rows = []
    for turn_id, entries in turns.items():
        for role, content in entries:
            # 工具归档没有供应商 tool_call_id；使用标注角色的 JSON 保存完整原文。
            rows.append({"role": "assistant" if role != "user" else "user",
                         "content": _encoded({"turn_id": turn_id, "role": role, "content": content})})
    return rows


def _assemble(summary, turns, question):
    """组合摘要、完整近期轮次和本轮问题，后者独立保留。"""
    memory = [{"role": "assistant", "content": _encoded({"history_summary": summary})}] if summary else []
    return [*memory, *_history_messages(turns), question]


def _compact_material(turns):
    """过长的近期工具和卡片用可定位的轮次与来源编号代替。"""
    compressed = {}
    for turn_id, entries in turns.items():
        compressed[turn_id] = []
        for role, value in entries:
            if role == "tool" and len(_encoded(value)) > 800:
                result = value.get("result")
                references = []
                if isinstance(result, list):
                    for item in result:
                        if isinstance(item, dict):
                            references.append({k: item[k] for k in ("job_id", "source_id") if k in item})
                value = {"name": value.get("name"), "references": references, "stored_turn_id": turn_id}
            elif role == "assistant" and value.get("cards"):
                value = {**value, "cards": [c["job_id"] for c in value["cards"]]}
            compressed[turn_id].append((role, value))
    return compressed


def build_context(db, user_id: int, cid: UUID, question: str, evidence: list[dict], budget: int) -> list[dict]:
    """预算超额才增量汇总旧轮，优先保留最近四轮和当前已确认资料。"""
    profile = owned_chat(db, user_id, cid, lock=True)["profile"]
    summary, cursor = db.execute("SELECT summary,covered_through FROM chats WHERE id=%s", (cid,)).fetchone()
    rows = db.execute(
        "SELECT t.id,m.role,m.content FROM turns t JOIN messages m ON m.turn_id=t.id "
        "WHERE t.chat_id=%s AND t.status='complete' AND t.id>%s ORDER BY t.id,m.id", (cid, cursor))
    turns = {}
    for turn_id, role, content in rows:
        turns.setdefault(turn_id, []).append((role, content))
    current = {"role": "user", "content": _encoded({"question": question, "profile": profile, "evidence": evidence})}
    # 为意图指令、JSON schema 与模型回复预留空间。
    available = budget - int(os.getenv("MODEL_RESERVED_TOKENS", "2048"))
    messages = _assemble(summary, turns, current)
    over = _tokens(messages) > available
    selected = turns_to_compact(list(turns), cursor, over)
    if selected:
        for turn_id in selected:
            batch = models_api.instructions(
                "增量更新滚动摘要。只保留已说事实、偏好更正、关键工具结果和历史推荐记录编号及顺序。",
                {"summary": summary, "turns": _compact_material({turn_id: turns[turn_id]})})
            record = models_api.model_json(batch, SUMMARY)
            if not isinstance(record.get("summary"), str) or not record["summary"].strip():
                raise models_api.ModelError("摘要不可用")
            summary = record["summary"]
        db.execute("UPDATE chats SET summary=%s,covered_through=%s WHERE id=%s AND covered_through=%s",
                   (summary, selected[-1], cid, cursor))
        turns = {n: entries for n, entries in turns.items() if n > selected[-1]}
        messages = _assemble(summary, turns, current)
    if _tokens(messages) > available:
        messages = _assemble(summary, _compact_material(turns), current)
    if _tokens(messages) > available:
        raise models_api.ModelError("当前问题与近期原文超过模型上下文窗口")
    return messages
