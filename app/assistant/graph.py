import json
import os
from datetime import datetime, timezone
from typing import TypedDict
from uuid import UUID

from fastapi import HTTPException
from langgraph.graph import END, START, StateGraph
from psycopg.types.json import Jsonb

from app import models_api
from app.assistant.context import build_context
from app.assistant.intent import classify
from app.assistant.match import compare_batch
from app.chats import owned_chat, save_fields
from app.jobs import collect, eligibility, search


class TurnState(TypedDict, total=False):
    """保存当前会话对话图的输入、工具中间结果和最终答复。"""
    db: object
    user_id: int
    cid: UUID
    turn_id: int
    question: str
    profile: dict
    intent: dict
    vector: list
    seen: set
    checked: set
    candidates: list
    verified: list
    pending: list
    retry_search: bool
    response: dict


def _tool(s, name, arguments, result):
    """保留工具入参和返回值，供复核、统计及压缩历史。"""
    s["db"].execute("INSERT INTO messages(turn_id,role,content) VALUES (%s,'tool',%s)",
                    (s["turn_id"], Jsonb({"name": name, "arguments": arguments, "result": result})))


def _read(s):
    """读取已确认的会话资料，识别意图并应用有原句支持的更正。"""
    profile = owned_chat(s["db"], s["user_id"], s["cid"])["profile"]
    messages = build_context(s["db"], s["user_id"], s["cid"], s["question"], [],
                             int(os.getenv("MODEL_CONTEXT_TOKENS", "32768")))
    intent, fields, extracts = classify(messages, s["question"])
    if fields:
        profile = save_fields(s["db"], s["user_id"], s["cid"], fields, extracts)
    _tool(s, "classify", {"text": s["question"]}, {"action": intent["action"], "fields": fields, "extracts": extracts})
    return {"profile": profile, "intent": intent}


def _route_intent(s):
    """路由推荐、历史岗位复核或普通回复。"""
    return {"recommend": "retrieve", "followup": "followup"}.get(s["intent"]["action"], "reply")


def _reply(s):
    """返回具体澄清问题或一般性答复。"""
    kind = "clarification" if s["intent"]["action"] == "clarify" else "answer"
    return {"response": {"kind": kind, "text": s["intent"].get("reply") or "你希望查找哪个方向的岗位？", "cards": []}}


def _followup(s):
    """将历史指代交给所属会话的岗位复核器。"""
    from app.assistant.history import followup
    return {"response": followup(s["db"], s["user_id"], s["cid"], s["intent"], s["question"])}


def _retrieve(s):
    """取得下一批尚未比较的合格岗位，并记录实际召回顺序。"""
    profile = s["profile"]
    query = " ".join([profile.get("direction", ""), *profile.get("experiences", [])]).strip() or s["question"]
    seen = set(s.get("seen", set()))
    at_time = datetime.now(timezone.utc)
    vector = s.get("vector")
    if search.embeddings_enabled():
        vector = vector or models_api.embed_query(query)
        candidates = search.search_page(s["db"], profile, vector, seen, at_time)
        method = "vector"
    else:
        candidates = search.search_text_page(s["db"], profile, query, seen, at_time)
        method = "text"
    ids = [job["job_id"] for job in candidates]
    _tool(s, "search_page", {"seen": sorted(seen), "query": query, "method": method}, {"job_ids": ids})
    return {"candidates": candidates, "seen": seen.union(ids), "vector": vector, "retry_search": False}


def _after_search(s):
    """有候选时做职责比对，耗尽时转向尚待核实的资格。"""
    return "compare" if s["candidates"] else "pending"


def _score(card):
    """先排有经历证据的岗位，再比较等级和已满足偏好。"""
    grades = [m["grade"] for m in card["matches"]]
    return (bool(set(grades) & {"direct", "partial"}), grades.count("direct"), grades.count("partial"),
            card.get("preferred_hits") or 0)


def _compare(s):
    """按批比较并记录职责依据，把方向相符的岗位加入待展示列表。"""
    results = compare_batch(s["profile"], s["candidates"])
    _tool(s, "compare_batch", {"job_ids": [r["job_id"] for r in s["candidates"]]}, results)
    verified = list(s.get("verified", []))
    for job, result in zip(s["candidates"], results):
        if result["direction_fit"]:
            card = {**job, **result}
            card["match_label"] = "有职责匹配依据" if _score(card)[0] else "可报名，职责匹配证据不足"
            verified.append(card)
    return {"verified": verified}


def _after_compare(s):
    """至少三岗有职责证据后即可复核出卡，否则继续取批。"""
    return "finish" if sum(_score(c)[0] for c in s["verified"]) >= 3 else "retrieve"


def _pending(s):
    """分页区分待补学生字段与待核实公告，各岗每轮最多查源一次。"""
    db, profile = s["db"], s["profile"]
    checked, unresolved = set(s.get("checked", set())), list(s.get("pending", []))
    changed = False
    while True:
        rows = eligibility.pending_jobs(db, profile, checked, datetime.now(timezone.utc))
        if not rows:
            break
        for row in rows:
            job_id = row["job_id"]
            checked.add(job_id)
            if row["state"] == "verify_source":
                sources = collect.read_sources(db, job_id, refresh=True)
                _tool(s, "read_sources", {"job_id": job_id}, sources)
                row = {**row, **eligibility.assess_job(db, job_id, profile, datetime.now(timezone.utc))}
                if row["state"] == "eligible":
                    changed = True
                    continue
            if row["state"] in ("ask_student", "verify_source"):
                unresolved.append(row)
    return {"checked": checked, "pending": unresolved, "retry_search": changed}


def _after_pending(s):
    """查证后新增合格岗位时重新检索，其他情形结束本轮。"""
    return "retrieve" if s["retry_search"] else "finish"


FIELD_NAMES = {"graduate_class": "毕业届别", "degree": "学历", "major": "专业", "certificates": "证书或分数",
               "experience_years": "工作年限", "required_cities": "必须满足的工作地点",
               "student_status": "目前是否在读", "days_per_week": "每周可以出勤几天",
               "office_proficiency": "是否熟练使用Office办公软件", "self_assessments": "公告所列个人能力的逐项确认"}


def _finish(s):
    """出卡前按当前时间重判资格，只有候选及疑点耗尽才返回零结果。"""
    db, profile = s["db"], s["profile"]
    cards, pending = [], list(s.get("pending", []))
    for card in sorted(s.get("verified", []), key=_score, reverse=True):
        assessment = eligibility.assess_job(db, card["job_id"], profile, datetime.now(timezone.utc))
        if assessment["state"] == "eligible":
            cards.append({**card, "eligibility_evidence": assessment["evidence"]})
            if len(cards) == 5:
                break
        elif assessment["state"] in ("verify_source", "ask_student"):
            pending.append(assessment)
    missing = sorted({field for row in pending if row["state"] == "ask_student" for field in row["missing_fields"]})
    if missing:
        request = "请补充" + "、".join(FIELD_NAMES.get(field, field) for field in missing) + "，以核对其他岗位的报名条件。"
    else:
        request = ""
    if cards:
        kind, text = "recommendations", f"找到 {len(cards)} 个可报名岗位。" + request
    elif missing:
        kind, text = "clarification", request
    elif pending:
        kind, text = "pending_verification", "相关岗位的公告仍待核实。" + str(pending[0].get("reason", ""))
    else:
        count = db.execute("SELECT count(*) FROM jobs").fetchone()[0]
        filters = json.dumps(profile, ensure_ascii=False)
        kind, text = "no_match", f"本次覆盖库内 {count} 个岗位。按当前资料与条件 {filters} 检索后，没有找到匹配岗位。"
    return {"response": {"kind": kind, "text": text, "cards": cards}}


def _compile():
    """编译单个助手状态图并连接检索补批和公告查证分支。"""
    graph = StateGraph(TurnState)
    for name, handler in (("read", _read), ("reply", _reply), ("followup", _followup), ("retrieve", _retrieve),
                          ("compare", _compare), ("pending", _pending), ("finish", _finish)):
        graph.add_node(name, handler)
    graph.add_edge(START, "read")
    graph.add_conditional_edges("read", _route_intent, ["retrieve", "followup", "reply"])
    graph.add_conditional_edges("retrieve", _after_search, ["compare", "pending"])
    graph.add_conditional_edges("compare", _after_compare, ["finish", "retrieve"])
    graph.add_conditional_edges("pending", _after_pending, ["finish", "retrieve"])
    for terminal in ("reply", "followup", "finish"):
        graph.add_edge(terminal, END)
    return graph.compile()


GRAPH = _compile()


def _profile_revision(db, cid):
    """取会话最近一次实际资料变更的版本，涵盖聊天、更正接口和简历确认。"""
    return db.execute(
        "SELECT COALESCE(max(id), 0) FROM profile_changes WHERE chat_id=%s", (cid,)
    ).fetchone()[0]


def run_turn(db, user_id: int, cid: UUID, request_id: UUID, text: str) -> dict:
    """串行化同会话消息，复用已完成请求并原子保存推荐顺序。"""
    owned_chat(db, user_id, cid, lock=True)
    row = db.execute("SELECT id,status,response,question FROM turns WHERE chat_id=%s AND request_id=%s",
                     (cid, request_id)).fetchone()
    if row:
        turn_id, status, response, original = row
        if text != original:
            raise HTTPException(409, "该请求编号已用于另一条消息")
        if status == "complete":
            return response
        has_newer_turn = db.execute(
            "SELECT EXISTS(SELECT 1 FROM turns WHERE chat_id=%s AND id>%s)", (cid, turn_id)
        ).fetchone()[0]
        if has_newer_turn or (response or {}).get("profile_revision") != _profile_revision(db, cid):
            raise HTTPException(409, "此请求之后已更新会话或资料，请按当前资料重新发起请求。")
        db.execute("DELETE FROM messages WHERE turn_id=%s AND role!='user'", (turn_id,))
    else:
        turn_id = db.execute("INSERT INTO turns(chat_id,request_id,question) VALUES (%s,%s,%s) RETURNING id",
                             (cid, request_id, text)).fetchone()[0]
        db.execute("INSERT INTO messages(turn_id,role,content) VALUES (%s,'user',%s)", (turn_id, Jsonb({"text": text})))
    db.execute("UPDATE chats SET title=CASE WHEN title='新会话' THEN left(%s,40) ELSE title END,"
               " updated_at=clock_timestamp() WHERE id=%s", (text, cid))
    try:
        state = GRAPH.invoke({"db": db, "user_id": user_id, "cid": cid, "question": text, "turn_id": turn_id},
                             config={"recursion_limit": 2048})
        result, status = state["response"], "complete"
    except (models_api.ModelError, TimeoutError, ConnectionError) as error:
        result = {"kind": "retryable_error", "text": "本轮推荐未完成，可以重试。", "cards": []}
        _tool({"db": db, "turn_id": turn_id}, "service_error", {}, {"type": type(error).__name__})
        status = "retryable_error"
    if result["cards"]:
        ids = [card["job_id"] for card in result["cards"]]
        result["recommendation_id"] = db.execute(
            "INSERT INTO recommendations(chat_id,turn_id,job_ids,cards) VALUES (%s,%s,%s,%s) RETURNING id",
            (cid, turn_id, ids, Jsonb(result["cards"])),
        ).fetchone()[0]
    db.execute("INSERT INTO messages(turn_id,role,content) VALUES (%s,'assistant',%s)", (turn_id, Jsonb(result)))
    stored_result = result
    if status == "retryable_error":
        stored_result = {**result, "profile_revision": _profile_revision(db, cid)}
    db.execute("UPDATE turns SET status=%s,response=%s WHERE id=%s", (status, Jsonb(stored_result), turn_id))
    return result
