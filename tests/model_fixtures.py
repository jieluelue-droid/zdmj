"""仅在测试中注入可控的模型，不向外部服务发送学生资料。"""
import json
import re


def _facts(text):
    """从固定样本构造带逐字引文的模型提取结果。"""
    pairs = []
    year = re.search(r"20\d\d", text)
    if year:
        pairs.append(("graduate_class", int(year.group()), year.group()))
    for name, value in (("degree", "本科"), ("major", "会计"), ("direction", "财务")):
        if value in text:
            pairs.append((name, value, value))
    if "北京" in text:
        pairs.append(("preferred_cities" if "优先" in text else "required_cities", ["北京"], "北京"))
    for phrase in ("独立完成对账", "整理材料交主管对账"):
        if phrase in text:
            pairs.append(("experiences", [phrase], phrase))
    return [{"field": name, "value_json": json.dumps(value, ensure_ascii=False), "quote": quote}
            for name, value, quote in pairs]


def _fixed_json(messages, schema):
    """按请求结构产生确定的意图、职责核对结果或滚动摘要。"""
    payload = json.loads(messages[-1]["content"])
    if schema["title"] == "resume_fields":
        return {"facts": _facts(payload["text"])}
    if schema["title"] == "turn_intent":
        question = payload["question"]
        ordinal = next((i for i, marker in enumerate("一二三四五六七八九", 1)
                        if "第" + marker in question or "第" + str(i) in question), None)
        topic = "salary" if any(w in question for w in ("薪", "工资")) else "eligibility"
        return {"action": "followup" if ordinal else "recommend", "facts": _facts(question),
                "ordinal": ordinal, "recommendation_id": None, "topic": topic, "reply": ""}
    if schema["title"] == "duty_comparison":
        jobs = []
        for job in payload["candidates"]:
            matches = []
            for duty in job["duties"]:
                experiences = payload["profile"].get("experiences", [])
                experience = next((q for q in experiences if q == duty["text"] or "对账" in q and "对账" in duty["text"]), "")
                grade = "direct" if experience and experience == duty["text"] else "partial" if experience else "insufficient"
                matches.append({"source_id": duty["source_id"], "duty_quote": duty["text"], "grade": grade,
                                "experience_quote": experience, "gap": "" if grade == "direct" else "缺独立负责证据"})
            jobs.append({"job_id": job["job_id"], "direction_fit": True, "matches": matches})
        return {"jobs": jobs}
    if schema["title"] == "rolling_summary":
        return {"summary": "此前完成了岗位推荐，保存了当时的证据和展示顺序。"}
    raise AssertionError(schema["title"])


def _fixed_embed(texts):
    """生成与同测试岗位向量处于同一空间的查询向量。"""
    return [[1.0, 0.0, 0.0] for _ in texts]


def install_models(monkeypatch):
    """为功能测试与同进程浏览器测试替换两个出站模型边界。"""
    from app import models_api
    monkeypatch.setenv("EMBED_MODEL", "fixture-vector")
    monkeypatch.setattr(models_api, "model_json", _fixed_json)
    monkeypatch.setattr(models_api, "embed", _fixed_embed)
    from app.jobs import search
    if hasattr(search, "embed"):
        monkeypatch.setattr(search, "embed", _fixed_embed)
