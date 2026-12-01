"""以真实浏览器走通公开站点的首次学生体验，记录可复核的观测。"""
import argparse
from datetime import datetime, timezone
from html import escape
import json
from pathlib import Path
import re
import secrets
import time
from uuid import uuid4
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import expect, sync_playwright


def write_report(output, report):
    """保存分阶段观测，失败时也能审阅此前完成的步骤。"""
    (output / "observations.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8")


def make_resume(browser, sample, path):
    """将合成简历按句排版为文字层 PDF，上传前验证可提取原文。"""
    from pypdf import PdfReader
    from io import BytesIO
    page = browser.new_page()
    try:
        lines = re.split(r"(?<=。)|(?<=、)(?=「)", sample["text"])
        paragraphs = "".join(f"<p>{escape(line.strip())}</p>" for line in lines if line.strip())
        page.set_content("<meta charset=utf-8><style>body{font:11pt 'Microsoft YaHei',sans-serif}p{margin:3pt 0}</style>"
                         "<h2>模拟学生简历</h2>" + paragraphs)
        content = page.pdf(format="A4", landscape=True,
                           margin={"top": "14mm", "bottom": "14mm", "left": "12mm", "right": "12mm"})
        extracted = "\n".join(p.extract_text() for p in PdfReader(BytesIO(content)).pages)
        assert str(sample["profile"]["graduate_class"]) in extracted and "实习" in extracted, "PDF 中文字体或文字层不可用"
        path.write_bytes(content)
    finally:
        page.close()


def authenticate(page, base, account, password, *, register):
    """通过网页创建或恢复模拟账号，凭据只在本次浏览器运行内使用。"""
    page.goto(base + ("/register" if register else "/login"), wait_until="domcontentloaded")
    page.get_by_label("账号").fill(account)
    page.get_by_label("密码").fill(password)
    page.get_by_role("button", name="注册并登录" if register else "登录", exact=True).click()
    page.wait_for_url(re.compile(r"/chat\?id="))
    expect(page.locator('#chat-list button[aria-current="true"]')).to_be_visible()
    return parse_qs(urlparse(page.url).query)["id"][0]


def send(page, question):
    """从学生输入框发送问题，等待真实接口和网页历史刷新。"""
    page.get_by_label("告诉我你的背景和求职意向").fill(question)
    # 锁定本轮聊天提交的响应。
    with page.expect_response(lambda r: r.url.endswith("/messages") and r.request.method == "POST",
                              timeout=180000) as wait:
        page.get_by_role("button", name="发送", exact=True).click()
    response = wait.value
    answer = response.json()
    assert response.ok, f"消息响应 {response.status} {answer.get('kind')}"
    expect(page.locator(".from-assistant").last).to_have_text(answer["text"], timeout=30000)
    return answer


def reenter(page, base, cid, account, password, displayed):
    """验证退出撤销会话、重登恢复同一聊天和原卡片展示顺序。"""
    page.get_by_role("button", name="退出").click()
    page.wait_for_url(base + "/login")
    assert page.request.get(base + "/api/chats").status == 401
    assert authenticate(page, base, account, password, register=False) == cid
    selector = page.locator("article.job-card")
    expect(selector).to_have_count(len(displayed))
    assert [int(card.get_attribute("data-job-id")) for card in selector.all()] == displayed
    assert page.request.get(base + "/api/chats/" + cid).json()["profile"]["student_status"] is False


def walk(args):
    """逐步核验上传、推荐、公告、追问和重登，并保存实际截图及版本。"""
    sample = next(json.loads(line) for line in args.samples.read_text(encoding="utf8").splitlines()
                  if json.loads(line)["resume_id"] == args.resume_id)
    if sample.get("synthetic") is not True:
        raise ValueError("请选择明确标记 synthetic 的自制模拟资料")
    base = args.url.rstrip("/")
    output = args.output
    output.mkdir(parents=True, exist_ok=True)
    account, password = "验收学生-" + uuid4().hex[:14], secrets.token_urlsafe(28)
    report = {"started_at": datetime.now(timezone.utc).isoformat(), "url": base, "resume_id": args.resume_id}
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel=args.channel or None)
        context = browser.new_context(viewport={"width": 1360, "height": 940})
        page = context.new_page()
        page.set_default_timeout(40000)
        try:
            health = page.request.get(base + "/healthz")
            assert health.ok and health.json()["status"] == "ok"
            report["revision"] = health.json()["revision"]
            pdf = output / "模拟学生简历.pdf"
            make_resume(browser, sample, pdf)
            cid = authenticate(page, base, account, password, register=True)
            report["chat_id"] = cid
            # 锁定此次上传简历的响应。
            with page.expect_response(lambda r: r.url.endswith("/resumes") and r.request.method == "POST",
                                      timeout=180000) as draft:
                page.get_by_label("上传 PDF 简历").set_input_files(pdf)
            assert draft.value.ok, f"上传失败 {draft.value.status}"
            report["draft_fields"] = sorted(draft.value.json()["fields"])
            expect(page.locator("#draft")).to_be_visible()
            page.locator("#draft").screenshot(path=output / "01-draft.png")
            assert page.request.get(base + "/api/chats/" + cid).json()["profile"] == {}
            corrected_year = int(sample["profile"]["graduate_class"]) + 1
            page.locator("#draft").get_by_label("毕业届别").fill(str(corrected_year))
            # 锁定简历资料确认响应。
            with page.expect_response(lambda r: r.url.endswith("/confirm")) as confirmation:
                page.get_by_role("button", name="确认资料").click()
            assert confirmation.value.ok
            profile = confirmation.value.json()
            assert profile["graduate_class"] == corrected_year
            report["confirmed"] = {"graduate_class": corrected_year, "fields": sorted(profile)}
            write_report(output, report)
            started = time.perf_counter()
            first = send(page, "请按我刚确认的简历推荐几个合适的金融实习岗位。")
            cards = first["cards"]
            report["recommendations"] = {"kind": first["kind"], "text": first["text"],
                "cards": [{"id": c["job_id"], "title": c["title"], "source_url": c["source_url"]} for c in cards]}
            write_report(output, report)
            assert 2 <= len(cards) <= 5, "本次真实结果未展示多个岗位，见 observations.json"
            expect(page.locator("article.job-card")).to_have_count(len(cards))
            report["visible_seconds"] = round(time.perf_counter() - started, 2)
            page.locator("article.job-card").first.screenshot(path=output / "02-card.png")
            with context.expect_page() as popup:
                page.locator("article.job-card").first.get_by_role("link", name="查看公告").click()
            original = popup.value
            original.wait_for_load_state("domcontentloaded")
            original.wait_for_function("document.body && document.body.innerText.trim().length > 60")
            report["source"] = {"url": original.url, "title": original.title(),
                                "text_excerpt": original.locator("body").inner_text()[:220]}
            original.screenshot(path=output / "03-source.png")
            original.close()
            write_report(output, report)
            followup = send(page, "上次第二个岗位我现在还能报名吗？")
            fixed = send(page, "更正一下：我已经毕业，不再在读。按更正后的资料，上次第二个岗位我还能报名吗？")
            report["followups"] = [{k: item.get(k) for k in ("job_id", "kind", "eligibility", "citations", "text")}
                                   for item in [followup, fixed]]
            write_report(output, report)
            assert followup["job_id"] == fixed["job_id"] == cards[1]["job_id"]
            assert followup["eligibility"] == "eligible" and fixed["eligibility"] == "ineligible" and fixed["citations"]
            displayed = [c["job_id"] for c in cards]
            reenter(page, base, cid, account, password, displayed)
            report["relogin"] = True
            page.screenshot(path=output / "04-restored.png")
            write_report(output, report)
            print("RELOGIN_VERIFIED", flush=True)
            if args.resume_after_restart:
                while not args.resume_after_restart.exists():
                    time.sleep(3)
                reenter(page, base, cid, account, password, displayed)
                report["after_restart_revision"] = page.request.get(base + "/healthz").json()["revision"]
            report["completed_at"] = datetime.now(timezone.utc).isoformat()
        except Exception as error:
            report["error"] = str(error).replace(password, "[redacted]").replace(account, "[redacted]")[:1200]
            page.screenshot(path=output / "failure.png", timeout=6000)
            raise
        finally:
            write_report(output, report)
            browser.close()


def main():
    """按命令行指定站点、合成样本和本机证据目录运行验收。"""
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", required=True)
    parser.add_argument("--samples", type=Path, default=Path("eval/resumes.jsonl"))
    parser.add_argument("--resume-id", default="resume-01")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--channel", default="")
    parser.add_argument("--resume-after-restart", type=Path)
    walk(parser.parse_args())


if __name__ == "__main__":
    main()
