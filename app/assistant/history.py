import re
from datetime import datetime, timezone
from uuid import UUID

from fastapi import HTTPException

from app.chats import owned_chat
from app.jobs import collect, eligibility

TOPICS = {
    "salary": ("薪资", re.compile(r"(薪资|工资|薪酬|待遇|面议|\d[\d,.]*(?:\s*[-~至到]\s*[\d,.]+)?\s*(?:元|万元|[kK](?![a-zA-Z])))")),
    "deadline": ("报名期限", re.compile(r"(截止|截至|报名时间|报名日期|有效期|招满即止)")),
    "apply": ("报名方式", re.compile(r"(报名方式|报名网址|投递|申请入口|报名入口|报名邮箱)")),
}


def resolve_job_id(db, user_id: int, cid: UUID, recommendation_id: int, ordinal: int) -> int:
    """按本人此会话实际推荐顺序定位岗位，序号从一开始。"""
    owned_chat(db, user_id, cid)
    row = db.execute(
        "SELECT r.job_ids[%s] FROM recommendations r JOIN chats c ON c.id=r.chat_id "
        "WHERE r.id=%s AND c.id=%s AND c.user_id=%s", (ordinal, recommendation_id, cid, user_id),
    ).fetchone()
    if not row or row[0] is None:
        raise HTTPException(404, "该次推荐中没有这个序号")
    return row[0]


def _facts(sources, topic):
    """从每个当前页面快照抽取对应字段原句，并保留来源和分歧。"""
    label, pattern = TOPICS[topic]
    citations, seen_urls = [], set()
    for source in sources:
        url = source["url"]
        if url in seen_urls:
            continue
        seen_urls.add(url)
        for line in (source.get("text") or "").splitlines():
            line = line.strip()
            if line and pattern.search(line) and line.rstrip("：:") not in ("薪资待遇", "薪资", "工资", "报名方式"):
                citations.append({"source_id": source["source_id"], "url": url, "quote": line,
                                  "source_kind": source["source_kind"]})
    if citations:
        details = []
        for item in citations:
            kind = "招聘原页" if item["source_kind"] == "original_public_page" else "岗位平台"
            details.append(f"{kind}记载“{item['quote']}”")
        text = "。".join(details) + "。"
        if topic == "salary" and any("以上" in c["quote"] for c in citations if c["source_kind"] == "original_public_page"):
            text += "招聘原页的该表述只确认了下限。"
        return "answer", text, citations
    original = next((s for s in sources if s["source_kind"] == "original_public_page" and s.get("text")), None)
    if original:
        return "answer", f"已核对的招聘公告未披露{label}。", []
    return "pending_verification", f"尚缺可核对{label}的招聘原文，该项待核实。", []


def followup(db, user_id, cid, intent, question):
    """复用推荐时的顺序，以当前资料和本岗公告回答历史岗位追问。"""
    profile = owned_chat(db, user_id, cid)["profile"]
    rec_id = intent.get("recommendation_id")
    if rec_id is None:
        row = db.execute("SELECT id FROM recommendations WHERE chat_id=%s ORDER BY id DESC LIMIT 1", (cid,)).fetchone()
        rec_id = row[0] if row else None
    ordinal = intent.get("ordinal")
    if type(ordinal) is not int or ordinal < 1 or rec_id is None:
        return {"kind": "clarification", "text": "请告诉我是本会话哪一次推荐中的第几个岗位。", "cards": []}
    try:
        job_id = resolve_job_id(db, user_id, cid, rec_id, ordinal)
    except HTTPException:
        return {"kind": "clarification", "text": "该次推荐中没有这个序号，请核对岗位顺序。", "cards": []}
    result = {"kind": "answer", "job_id": job_id, "recommendation_id": rec_id, "cards": []}
    topic = intent.get("topic", "eligibility")
    sources = collect.read_sources(db, job_id)
    if topic in TOPICS:
        result["kind"], result["text"], result["citations"] = _facts(sources, topic)
        return result
    if topic == "duties":
        rows = db.execute("SELECT source_id,text FROM current_job_duties WHERE job_id=%s ORDER BY source_id,position",
                          (job_id,)).fetchall()
        lookup = {s["source_id"]: s["url"] for s in sources}
        citations = [{"source_id": sid, "url": lookup[sid], "quote": text} for sid, text in rows if sid in lookup]
        from app.assistant.match import compare_batch
        job = {"job_id": job_id, "title": db.execute("SELECT title FROM jobs WHERE id=%s", (job_id,)).fetchone()[0],
               "duties": [{"source_id": c["source_id"], "text": c["quote"]} for c in citations]}
        matches = compare_batch(profile, [job])[0]["matches"] if citations else []
        labels = {"direct": "直接支持", "partial": "部分支持", "insufficient": "证据不足"}
        parts = [f"“{m['duty_quote']}”：{labels[m['grade']]}。{m['experience_quote']} {m['gap']}".strip() for m in matches]
        return {**result, "kind": "answer" if citations else "pending_verification",
                "text": "\n".join(parts) or "岗位职责原文待核实。", "matches": matches, "citations": citations}
    assessed = eligibility.assess_job(db, job_id, profile, datetime.now(timezone.utc))
    state = assessed["state"]
    if state == "verify_source":
        sources = collect.read_sources(db, job_id, refresh=True)
        assessed = eligibility.assess_job(db, job_id, profile, datetime.now(timezone.utc))
        state = assessed["state"]
    lookup = {s["source_id"]: s for s in sources}
    citations = [{**e, "url": lookup[e["source_id"]]["url"]} for e in assessed["evidence"]
                 if e.get("source_id") in lookup and e.get("quote")]
    labels = {"eligible": "当前仍可报名", "ineligible": "当前不符合报名条件",
              "ask_student": "还需补充学生资料", "verify_source": "公告条件待核实"}
    text = f"第 {ordinal} 个岗位{labels[state]}。{assessed['reason']}"
    if citations:
        text += " " + "；".join(c["quote"] for c in citations)
    return {**result, "kind": {"ask_student": "clarification", "verify_source": "pending_verification"}.get(state, "answer"),
            "eligibility": state, "text": text, "citations": citations}
