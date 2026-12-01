import argparse
from collections import Counter
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from uuid import uuid4

from app.db import ROOT, connect


STATES = {"eligible", "ineligible", "ask_student", "verify_source"}
CARD_PROBE = """
// 以浏览器提交表单为起点，记录新卡片首次进入页面渲染的时刻。
() => {
    const stream = document.querySelector("#stream");
    window.evalCardMs = null;
    let submittedAt;
    // 只记录本次评测的首次提交。
    const start = () => { submittedAt = performance.now(); };
    // 表单提交后等待新岗位卡片渲染。
    const observe = () => {
        if (submittedAt === undefined || !stream.querySelector(".job-card")) return;
        observer.disconnect();
        // 在渲染帧读取计时，保证卡片已具备可见布局。
        const capture = () => {
            if (stream.querySelector(".job-card")?.getClientRects().length)
                window.evalCardMs = performance.now() - submittedAt;
        };
        requestAnimationFrame(capture);
    };
    const observer = new MutationObserver(observe);
    document.querySelector("#message-form").addEventListener("submit", start, {capture: true, once: true});
    observer.observe(stream, {childList: true, subtree: true});
}
"""


def score(first_ids: list[int], suitable_ids: set[int], shown_states: list[str]) -> tuple[int, int, int]:
    """汇总首批唯一命中、已标合适总数和已核查的资格误荐数。"""
    return len(set(first_ids[:10]) & suitable_ids), len(suitable_ids), sum(
        state != "eligible" for state in shown_states
    )


def read_first_batch(db, user_id, chat_id, request_id):
    """只读取属于当前评测账号、会话和浏览器请求的首批检索日志。"""
    row = db.execute(
        """SELECT msg.content->'result'->'job_ids'
           FROM chats AS chat JOIN turns AS turn ON turn.chat_id = chat.id
           JOIN messages AS msg ON msg.turn_id = turn.id
           WHERE chat.user_id = %s AND chat.id = %s AND turn.request_id = %s
             AND msg.role = 'tool' AND msg.content->>'name' = 'search_page'
           ORDER BY msg.id LIMIT 1""", (user_id, chat_id, request_id),
    ).fetchone()
    return row[0] or [] if row else []


def _job_ids(db, site_ids, observed):
    """将标注中稳定站内编号和运行中数据库编号映射到同一批岗位。"""
    return dict(db.execute(
        """SELECT source_job_id, id FROM jobs WHERE source_site = 'zhidianmijin.com.cn'
           AND (source_job_id = ANY(%s::text[]) OR id = ANY(%s::bigint[]))""",
        (site_ids, observed),
    ).fetchall())


def _response_for_chat(response):
    """识别普通聊天表单发起的推荐请求。"""
    return response.request.method == "POST" and response.url.endswith("/messages")


def _run_case(page, db, resume, site_ids, user_id, timeout_ms):
    """从聊天页面提交一份模拟简历并保存首次展示耗时和关联日志。"""
    from playwright.sync_api import TimeoutError as PlaywrightTimeout

    previous_url = page.url
    page.locator("#new-chat").click()
    page.wait_for_url(_new_chat_url(previous_url))
    page.locator("#stream .empty").wait_for()
    page.evaluate(CARD_PROBE)
    page.locator("#message").fill(resume["text"])
    started_at = datetime.now(timezone.utc).isoformat()
    with page.expect_response(_response_for_chat, timeout=timeout_ms) as observed:
        page.locator("#message-form button[type=submit]").click()
    response = observed.value
    chat_id = response.url.rsplit("/", 2)[1]
    request_id = response.request.post_data_json["request_id"]
    try:
        payload = response.json()
    except ValueError:
        payload = {}
    kind = payload.get("kind") or "service_error"
    cards = payload.get("cards") or []
    latency = None
    shown = []
    if response.ok and cards:
        try:
            page.wait_for_function("window.evalCardMs !== null", timeout=timeout_ms)
        except PlaywrightTimeout:
            kind = "browser_error"
        else:
            latency = round(page.evaluate("window.evalCardMs"), 1)
            shown = [int(value) for value in page.locator("#stream .job-card").evaluate_all(
                "cards => cards.map(card => card.dataset.jobId)"
            )]
            if shown != [card["job_id"] for card in cards]:
                kind = "browser_error"
    first_ids = read_first_batch(db, user_id, chat_id, request_id)
    return {
        "resume_id": resume["resume_id"], "scenario": resume.get("scenario"),
        "request_id": request_id, "chat_id": chat_id, "submitted_at": started_at,
        "http_status": response.status, "kind": kind, "latency_ms": latency, "first_job_ids": first_ids,
        "cards": cards, "shown_job_ids": shown, "response_text": payload.get("text"),
        "job_ids_by_source": _job_ids(db, site_ids, first_ids + [card["job_id"] for card in cards]),
        "models": {"chat": os.environ.get("CHAT_MODEL"), "embed": os.environ.get("EMBED_MODEL")},
    }


def _new_chat_url(url):
    """构造新会话跳转完成的判断。"""
    def has_new_chat(candidate):
        """确认路径已包含与上一会话不同的明确编号。"""
        return "/chat?id=" in candidate and candidate != url

    return has_new_chat


def _read_jsonl(path, *, optional=False):
    """读取逐行 JSON，允许尚未产生的运行或人工复核文件。"""
    if optional and not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8-sig").splitlines() if line.strip()]


def _write_run(args, resumes, labels):
    """用临时账号运行普通浏览器入口，并逐份保留已完成或失败的观测。"""
    from playwright.sync_api import Error, sync_playwright

    args.runs.parent.mkdir(parents=True, exist_ok=True)
    work_file = args.runs.with_suffix(".in-progress.jsonl")
    site_ids = sorted({label["site_job_id"] for label in labels if label.get("site_job_id")})
    with connect() as db, sync_playwright() as runner, work_file.open("w", encoding="utf-8") as output:
        browser = runner.chromium.launch(channel=args.browser_channel or None)
        page = browser.new_page()
        page.set_default_timeout(args.timeout_ms)
        page.goto(args.base_url.rstrip("/") + "/register")
        page.locator('[name="account"]').fill("evaluation-" + uuid4().hex)
        page.locator('[name="password"]').fill(uuid4().hex + uuid4().hex)
        page.locator('#auth-form button[type="submit"]').click()
        page.wait_for_url("**/chat*")
        page.locator("#stream .empty").wait_for()
        user_id = page.request.get(args.base_url.rstrip("/") + "/api/me").json()["id"]
        previous_url = page.url
        for resume in resumes:
            try:
                record = _run_case(page, db, resume, site_ids, user_id, args.timeout_ms)
            except Error as error:
                record = {"resume_id": resume["resume_id"], "scenario": resume.get("scenario"),
                          "kind": "browser_error", "error_type": type(error).__name__}
                page.goto(previous_url)
                page.locator("#new-chat").wait_for()
            output.write(json.dumps(record, ensure_ascii=False) + "\n")
            output.flush()
        browser.close()
    work_file.replace(args.runs)


def _is_human(item):
    """要求复核记录明确来自人工并具备复核人和时间。"""
    return (item.get("review_status") == "human_reviewed" and bool(item.get("reviewed_by"))
            and bool(item.get("reviewed_at")))


def _known_job_id(item, run):
    """按本次记录解析人工材料中的稳定岗位身份。"""
    return item.get("job_id") or run.get("job_ids_by_source", {}).get(item.get("site_job_id"))


def render_report(runs, labels, reviews, resumes=()):
    """以人为复核范围为分母，分别记录误荐、未核、无正样本和失败。"""
    run_by_id = {run["resume_id"]: run for run in runs}
    identifiers = dict.fromkeys([*(item["resume_id"] for item in resumes), *run_by_id])
    report_rows = []
    incidents = []
    counts = Counter()
    for rid in identifiers:
        run = run_by_id.get(rid, {})
        kind = run.get("kind", "未运行")
        first_ids = run.get("first_job_ids", [])
        candidate_labels = [item for item in labels if item["resume_id"] == rid and _is_human(item)]
        positive = {job_id for item in candidate_labels if item.get("suitable") is True
                    and (job_id := _known_job_id(item, run)) is not None}
        unindexed_positive = {item["site_job_id"] for item in candidate_labels
                              if item.get("suitable") is True and item.get("site_job_id")
                              and _known_job_id(item, run) is None}
        shown = set(run.get("shown_job_ids", [card["job_id"] for card in run.get("cards", [])]))
        reviewed = {_known_job_id(item, run): item for item in reviews
                    if item["resume_id"] == rid and _is_human(item) and item.get("request_id") == run.get("request_id")
                    and item.get("qualification_state") in STATES and run.get("request_id")}
        states = [reviewed[job_id]["qualification_state"] for job_id in shown if job_id in reviewed]
        hits, total, misc = score(first_ids, positive, states)
        total += len(unindexed_positive)
        missing = len(shown) - len(states)
        counts[kind] += 1
        counts["unreviewed"] += missing
        counts["wrong"] += misc
        counts["reviewed"] += len(states)
        counts["no_positives"] += bool(run and candidate_labels and not total)
        counts["positive_cases"] += bool(total)
        counts["hit_in_display"] += bool(shown & positive)
        timing = f'{run["latency_ms"]:.1f} ms' if run.get("latency_ms") is not None else "—"
        recall = f"{hits}/{total}" if total and "first_job_ids" in run else "不适用"
        report_rows.append(f"| {rid} | {kind} | {recall} | {timing} | {misc if states else '—'} | {missing} |")
        for job_id in sorted(shown):
            state = reviewed.get(job_id, {}).get("qualification_state")
            if state != "eligible":
                incidents.append(f"- {rid} · 岗位 {job_id} · {state or '待人工核实'} · 请求 {run.get('request_id')}")
        if kind in {"retryable_error", "browser_error", "service_error"}:
            incidents.append(f"- {rid} · {kind} · HTTP {run.get('http_status', '未取得响应')}"
                             f" · 请求 {run.get('request_id', '未取得')}")
    humans = sum(map(_is_human, labels))
    lines = [
        "# 推荐质量评测",
        "",
        f"共 {len(identifiers)} 份模拟简历。浏览器已运行 {len(runs)} 份。"
        f"配对标签 {len(labels)} 组，人工复核 {humans} 组。",
        "",
        "| 简历 | 运行结果 | 首批命中／人工标注合适总数 | 首张卡片 | 已核资格误荐 | 展示后待核 |",
        "| --- | --- | --- | --- | --- | --- |",
        *report_rows,
        "",
        f"已核查 {counts['reviewed']} 张，已核误荐 {counts['wrong']} 张，待核实 {counts['unreviewed']} 张。",
        f"有人工标签且无正样本 {counts['no_positives']} 份，展示已标正样本 {counts['hit_in_display']} 份。",
        f"检索完成零结果 {counts['no_match']} 份，模型或服务失败 {counts['service_error'] + counts['retryable_error']} 份，"
        f"浏览器异常 {counts['browser_error']} 份，未运行 {counts['未运行']} 份。",
    ]
    if (humans < len(labels) or not humans or counts["unreviewed"] or counts["wrong"]
            or counts["positive_cases"] > counts["hit_in_display"]
            or any(counts[kind] for kind in ("retryable_error", "service_error", "browser_error", "未运行"))):
        lines.extend(["", "质量验收未完成。"])
    if incidents:
        lines.extend(["", "## 待复核及失败记录", "", *incidents])
    lines.extend([
        "",
        "启动接有真实模型的应用后，执行 `uv run python -m scripts.evaluate run`。"
        "浏览器观测包括实际展示卡、原始证据、首批岗位、模型配置和首次展示耗时。",
        "",
        "以当次请求编号记录每张卡的资格、职责引文和人工核对信息，标明 `human_reviewed`、复核人和时间。"
        "执行 `uv run python -m scripts.evaluate report` 更新此页。"
        " [浏览器观测](../eval/runs.jsonl) · [卡片复核](../eval/reviewed-cards.jsonl)",
        "",
    ])
    return "\n".join(lines)


def main():
    """运行浏览器评测或从已保存材料生成评测报告。"""
    parser = argparse.ArgumentParser(description="运行可复查的岗位推荐评测")
    parser.add_argument("command", choices=("run", "report"))
    parser.add_argument("--base-url", default=os.environ.get("EVAL_BASE_URL", "http://127.0.0.1:8000"))
    parser.add_argument("--browser-channel", default=os.environ.get("EVAL_BROWSER_CHANNEL", ""))
    parser.add_argument("--timeout-ms", default=180_000, type=int)
    parser.add_argument("--resumes", default=ROOT / "eval/resumes.jsonl", type=Path)
    parser.add_argument("--labels", default=ROOT / "eval/labels.jsonl", type=Path)
    parser.add_argument("--reviews", default=ROOT / "eval/reviewed-cards.jsonl", type=Path)
    parser.add_argument("--runs", default=ROOT / "eval/runs.jsonl", type=Path)
    parser.add_argument("--output", default=ROOT / "delivery/evaluation.md", type=Path)
    args = parser.parse_args()
    resumes = _read_jsonl(args.resumes)
    labels = _read_jsonl(args.labels, optional=True)
    if args.command == "run":
        _write_run(args, resumes, labels)
    runs = _read_jsonl(args.runs, optional=True)
    reviews = _read_jsonl(args.reviews, optional=True)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(render_report(runs, labels, reviews, resumes), encoding="utf-8")


if __name__ == "__main__":
    main()
