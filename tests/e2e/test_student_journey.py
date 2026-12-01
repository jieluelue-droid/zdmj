import re
from urllib.parse import parse_qs, urlparse
from uuid import RFC_4122, UUID, uuid4

import pytest
from playwright.sync_api import expect

from tests.test_resumes import make_pdf


PASSWORD = " 模拟学生 密码  "
FULL_REQUEST = "我是2027届会计本科生，只看北京财务岗，曾独立完成对账。"


def _sign_in(page, live_url, account, *, existing=False):
    """通过公开表单使用原样账号密码注册或登录，并等待聊天就绪。"""
    page.goto(f"{live_url}/{'login' if existing else 'register'}")
    page.get_by_label("账号").fill(account)
    page.get_by_label("密码").fill(PASSWORD)
    submit = page.get_by_role("button", name="登录" if existing else "注册并登录", exact=True)
    with page.expect_response(f"{live_url}/api/auth/login") as login:
        if existing:
            submit.click()
        else:
            with page.expect_response(f"{live_url}/api/auth/register") as registration:
                submit.click()
            assert registration.value.status == 201, registration.value.text()
    assert login.value.status == 204, login.value.text()
    expect(page).to_have_url(re.compile(r"/chat\?id="))
    expect(page.locator('#chat-list button[aria-current="true"]')).to_be_visible()
    expect(page.locator("#profile-fields dd").first).to_be_visible()
    return parse_qs(urlparse(page.url).query)["id"][0]


def _send(page, question):
    """从聊天表单提交文字并返回实际消息接口响应。"""
    page.get_by_label("告诉我你的背景和求职意向").fill(question)
    with page.expect_response(
        # 只等待这次学生发送消息的提交响应。
        lambda response: response.url.endswith("/messages") and response.request.method == "POST"
    ) as response:
        page.get_by_role("button", name="发送", exact=True).click()
    return response.value


def _mock_announcement(route):
    """给测试岗位的保留域名返回可见公告，避免任何外部网络请求。"""
    route.fulfill(status=200, content_type="text/plain; charset=utf-8", body="模拟招聘公告")


def _pdf_payload():
    """返回浏览器测试请求需要的完整 multipart PDF 字段。"""
    return {
        "file": {"name": "模拟学生简历.pdf", "mimeType": "application/pdf", "buffer": make_pdf(b"Graduation 2027")}
    }


def test_login_required(page, live_url):
    """直接打开受保护页面时看到登录表单且聊天 API 返回 401。"""
    page.goto(f"{live_url}/chat")
    expect(page.get_by_label("账号")).to_be_visible()
    expect(page.get_by_label("密码")).to_be_visible()
    expect(page.get_by_role("link", name="注册")).to_be_visible()
    assert page.request.get(f"{live_url}/api/chats").status == 401


def test_register_then_login_with_slow_commit(page, live_url, slow_registration_commit):
    """注册事务慢时，网页仍能在收到 201 后立即登录。"""
    _sign_in(page, live_url, "慢提交学生")


def test_recommends_from_text(page, live_url, three_jobs):
    """仅用文字输入便可得到包含岗位职责和本人经历双引文的卡片。"""
    _sign_in(page, live_url, " 纯文字学生 ")
    expect(page.get_by_text("还没有已确认的资料")).to_be_visible()
    response = _send(page, FULL_REQUEST)
    assert response.ok, response.text()
    cards = page.get_by_role("article")
    expect(cards).to_have_count(3)
    expect(cards.first.get_by_text("最近核实", exact=False)).to_be_visible()
    expect(cards.first.get_by_text("岗位原文 · 独立完成对账")).to_be_visible()
    expect(cards.first.get_by_text("你的经历 · 独立完成对账")).to_be_visible()
    expect(page.locator("#profile-fields")).to_contain_text("2027")


def test_sends_from_insecure_ip_origin(page, live_url, three_jobs):
    """让浏览器使用真实的非安全 HTTP IP 上下文，通过本机后端核对 v4 请求编号。"""
    origin = "http://192.0.2.1"

    def forward_to_local_app(route):
        """将文档示例 IP 的请求全部转到本机测试应用。"""
        response = route.fetch(url=live_url + route.request.url.removeprefix(origin))
        route.fulfill(response=response)

    page.context.route(f"{origin}/**", forward_to_local_app)
    page.set_default_timeout(5000)
    _sign_in(page, origin, "测试 IP 网页学生")
    assert page.evaluate("isSecureContext") is False
    assert page.evaluate("typeof crypto.randomUUID") == "undefined"
    assert page.evaluate("typeof crypto.getRandomValues") == "function"
    first = _send(page, FULL_REQUEST)
    assert first.ok, first.text()
    expect(page.get_by_role("article")).to_have_count(3)
    second = _send(page, "上次第二个岗位我还能报吗？")
    assert second.ok, second.text()
    issued_ids = [UUID(response.request.post_data_json["request_id"]) for response in (first, second)]
    assert all(value.version == 4 and value.variant == RFC_4122 for value in issued_ids)
    assert issued_ids[0] != issued_ids[1]
    expect(page.get_by_role("button", name="发送", exact=True)).to_be_enabled()
    page.context.unroute_all(behavior="wait")


def test_mobile_can_follow_up_in_long_results(new_context, live_url, seed_job):
    """触控用户阅读长岗位列表中段时可以直接跳到输入框继续追问。"""
    for index in range(10):
        seed_job(title=f"财务测试岗 {index + 1}")
    mobile = new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
    page = mobile.new_page()
    _sign_in(page, live_url, "测试移动追问学生")
    jump = page.get_by_role("button", name="继续提问", exact=True)
    expect(jump).to_be_hidden()
    assert _send(page, FULL_REQUEST).ok
    cards = page.get_by_role("article")
    expect(cards).to_have_count(5)
    assert _send(page, "再看看北京的财务岗。").ok
    expect(cards).to_have_count(10)
    cards.nth(4).scroll_into_view_if_needed()
    textarea = page.get_by_label("告诉我你的背景和求职意向")
    expect(textarea).not_to_be_in_viewport()
    expect(jump).to_be_in_viewport()
    jump.tap()
    expect(textarea).to_be_in_viewport()
    expect(textarea).to_be_focused()
    response = _send(page, "上次第二个岗位我还能报吗？")
    assert response.ok, response.text()
    expect(page.get_by_text("第 2 个岗位当前仍可报名。", exact=False).first).to_be_visible()


def test_pdf_confirmation_recommendations_and_restore(page, live_url, text_pdf_path, three_jobs):
    """上传并校正 PDF 后核对三岗、公告链接、第二岗追问及重新登录恢复。"""
    first_chat = _sign_in(page, live_url, " 简历学生 ")
    page.get_by_role("button", name="新建会话").click()
    expect(page).not_to_have_url(f"{live_url}/chat?id={first_chat}")
    current_url = page.url
    expect(page.locator('#chat-list button[aria-current="true"]')).to_be_visible()
    page.get_by_label("上传 PDF 简历").set_input_files(text_pdf_path)
    expect(page.get_by_role("heading", name="核对简历资料")).to_be_visible()
    expect(page.get_by_text("还没有已确认的资料")).to_be_visible()
    year = page.get_by_label("毕业届别")
    expect(year).to_have_value("2026")
    year.fill("2027")
    page.get_by_role("button", name="确认资料").click()
    expect(page.locator("#profile-fields")).to_contain_text("2027")
    assert _send(page, "我是会计本科生，只看北京财务岗，曾独立完成对账。").status == 200
    cards = page.get_by_role("article")
    expect(cards).to_have_count(3)
    shown_ids = [int(card.get_attribute("data-job-id")) for card in cards.all()]
    assert set(shown_ids) == set(three_jobs)
    shown_titles = [three_jobs[job_id][0] for job_id in shown_ids]
    for card, job_id in zip(cards.all(), shown_ids):
        title, _, apply_url = three_jobs[job_id]
        expect(card.get_by_role("heading")).to_have_text(title)
        expect(card.get_by_role("link", name="查看公告")).to_have_attribute(
            "href", re.compile(r"^https://example\.test/")
        )
        apply = card.get_by_role("link", name="去报名")
        if apply_url:
            expect(apply).to_have_attribute("href", apply_url)
        else:
            expect(apply).to_have_count(0)
    page.context.route("https://example.test/**", _mock_announcement)
    with page.expect_popup() as opened:
        cards.first.get_by_role("link", name="查看公告").click()
    expect(opened.value.get_by_text("模拟招聘公告")).to_be_visible()
    opened.value.close()
    followup = _send(page, "上次第二个岗位薪资是多少？")
    assert followup.ok, followup.text()
    assert followup.json()["job_id"] == shown_ids[1]
    expect(page.get_by_text(three_jobs[shown_ids[1]][1], exact=False).first).to_be_visible()
    page.get_by_role("button", name="退出").click()
    expect(page).to_have_url(f"{live_url}/login")
    _sign_in(page, live_url, " 简历学生 ", existing=True)
    page.get_by_role("link", name="历史会话").click()
    expect(page.get_by_role("heading", name="历史会话")).to_be_visible()
    page.locator("#chat-list button").first.click()
    expect(page).to_have_url(current_url)
    expect(page.get_by_role("article").get_by_role("heading")).to_have_text(shown_titles)
    expect(page.locator("#profile-fields")).to_contain_text("2027")
    expect(page.get_by_text("上次第二个岗位薪资是多少？")).to_be_visible()


def test_sessions_and_drafts_are_private(page, new_context, live_url, three_jobs):
    """在两个独立浏览器会话间检查草稿、资料、对话、推荐和退出失效。"""
    cid = _sign_in(page, live_url, "学生甲")
    own = f"{live_url}/api/chats/{cid}"
    uploaded = page.request.post(own + "/resumes", multipart=_pdf_payload())
    assert uploaded.ok, uploaded.text()
    draft = own + "/resumes/" + uploaded.json()["draft_id"] + "/confirm"
    assert _send(page, FULL_REQUEST).status == 200
    expect(page.get_by_role("article")).to_have_count(3)

    other = new_context().new_page()
    other_id = _sign_in(other, live_url, "学生乙")
    assert other_id != cid
    assert [row["id"] for row in other.request.get(f"{live_url}/api/chats").json()] == [other_id]
    assert other.request.get(own).status == 404
    assert other.request.patch(own + "/profile", data={"fields": {"graduate_class": 2026}}).status == 404
    assert other.request.post(own + "/resumes", multipart=_pdf_payload()).status == 404
    assert other.request.post(draft, data={"fields": {"graduate_class": 2026}}).status == 404
    assert other.request.post(
        own + "/messages", data={"text": "上次第二个岗位还能报吗？", "request_id": str(uuid4())}
    ).status == 404
    other.goto(f"{live_url}/chat?id={cid}")
    expect(other.get_by_role("status")).to_contain_text("会话不存在")
    expect(other.get_by_role("article")).to_have_count(0)
    expect(other.locator("#profile-fields")).not_to_contain_text("2027")
    assert page.request.get(own).json()["profile"]["graduate_class"] == 2027

    session = next(cookie["value"] for cookie in page.context.cookies() if cookie["name"] == "session")
    page.get_by_role("button", name="退出").click()
    expect(page).to_have_url(f"{live_url}/login")
    old_session = {"Cookie": f"session={session}"}
    assert page.request.get(own, headers=old_session).status == 401
    assert page.request.get(f"{live_url}/api/chats", headers=old_session).status == 401
    assert page.request.post(own + "/resumes", headers=old_session, multipart=_pdf_payload()).status == 401
    assert page.request.post(
        own + "/messages", headers=old_session, data={"text": "继续", "request_id": str(uuid4())}
    ).status == 401
    assert page.request.post(draft, headers=old_session, data={"fields": {"graduate_class": 2027}}).status == 401


@pytest.mark.parametrize(
    ("sample", "contents", "status", "visible_error"),
    [
        ("扫描简历.pdf", None, 422, "未提取到文字"),
        ("损坏简历.pdf", b"%PDF-broken", 422, "PDF 损坏"),
        ("伪装简历.pdf", b"not a PDF", 415, "仅支持 PDF"),
    ],
)
def test_invalid_pdf_recovers_through_text(
    page, live_url, three_jobs, tmp_path, scan_pdf, sample, contents, status, visible_error
):
    """扫描件、损坏文件和伪装后缀都提供文字输入恢复路径。"""
    _sign_in(page, live_url, " 上传恢复学生 ")
    path = tmp_path / sample
    path.write_bytes(contents if contents is not None else scan_pdf)
    with page.expect_response(
        # 只等待当前上传文件对应的响应。
        lambda response: response.url.endswith("/resumes") and response.request.method == "POST"
    ) as response:
        page.get_by_label("上传 PDF 简历").set_input_files(path)
    assert response.value.status == status
    expect(page.get_by_role("status")).to_contain_text(visible_error)
    expect(page.get_by_role("status")).to_contain_text("粘贴文字")
    expect(page.get_by_text("还没有已确认的资料")).to_be_visible()
    assert _send(page, FULL_REQUEST).status == 200
    expect(page.get_by_role("article")).to_have_count(3)


def test_model_timeout_retries_the_same_request(page, live_url, three_jobs, monkeypatch):
    """将一次真实后端 503 恢复为同一请求号的单条对话及推荐。"""
    from app import models_api
    from app.jobs import search

    cid = _sign_in(page, live_url, "重试学生")

    def timeout(_texts):
        """模拟浏览器推荐期间检索向量服务的超时。"""
        raise models_api.ModelError("timeout")

    with monkeypatch.context() as patch:
        patch.setattr(search, "embed", timeout)
        failure = _send(page, FULL_REQUEST)
        assert failure.status == 503, failure.text()
        expect(page.get_by_role("status")).to_contain_text("重新发送可重试")
        expect(page.get_by_label("告诉我你的背景和求职意向")).to_have_value(FULL_REQUEST)
        expect(page.get_by_role("article")).to_have_count(0)
    recovered = _send(page, FULL_REQUEST)
    assert recovered.ok, recovered.text()
    assert recovered.request.post_data_json == failure.request.post_data_json
    expect(page.get_by_role("article")).to_have_count(3)
    expect(page.locator("#profile-fields")).to_contain_text("2027")
    chat = page.request.get(f"{live_url}/api/chats/{cid}").json()
    assert len(chat["recommendations"]) == 1
    assert [item["content"]["text"] for item in chat["messages"] if item["role"] == "user"] == [FULL_REQUEST]


def test_outdated_retry_requires_a_new_request(page, live_url, three_jobs, monkeypatch):
    """会话资料已更新后显示 409 提示，再次提交使用新的请求编号。"""
    from app import models_api
    from app.jobs import search

    cid = _sign_in(page, live_url, "旧请求重试学生")
    profile = f"{live_url}/api/chats/{cid}/profile"
    assert page.request.patch(profile, data={"fields": {"graduate_class": 2027}}).ok
    question = "帮我推荐财务岗"

    def timeout(_texts):
        """在旧请求中模拟向量模型故障。"""
        raise models_api.ModelError("timeout")

    with monkeypatch.context() as patch:
        patch.setattr(search, "embed", timeout)
        initial = _send(page, question)
        assert initial.status == 503
    expect(page.get_by_role("status")).to_contain_text("重新发送可重试")
    assert page.request.patch(profile, data={"fields": {"graduate_class": 2026}}).ok
    stale = _send(page, question)
    assert stale.status == 409
    assert stale.request.post_data_json == initial.request.post_data_json
    expect(page.get_by_role("status")).to_contain_text("请按当前资料重新发起请求")
    expect(page.get_by_role("status")).not_to_contain_text("重新发送可重试")

    restarted = _send(page, question)
    assert restarted.ok, restarted.text()
    assert restarted.request.post_data_json["request_id"] != stale.request.post_data_json["request_id"]
    expect(page.locator("#profile-fields")).to_contain_text("2026")
    expect(page.get_by_role("article")).to_have_count(0)
