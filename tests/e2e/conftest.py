import os
import socket
from contextlib import contextmanager
from io import BytesIO
from threading import Thread
from time import monotonic, sleep

import pytest
import uvicorn
from fastapi import Request

from app.db import get_db
from tests.model_fixtures import install_models
from tests.test_resumes import make_pdf


@pytest.fixture(scope="session")
def browser_type_launch_args(browser_type_launch_args):
    """允许本机指定已安装的 Chromium，其余环境使用 Playwright 默认浏览器。"""
    executable = os.getenv("PLAYWRIGHT_CHROMIUM_EXECUTABLE")
    if not executable:
        return browser_type_launch_args
    return {**browser_type_launch_args, "executable_path": executable}


@pytest.fixture
def live_url(test_app, monkeypatch):
    """在随机回环端口运行真实 FastAPI 应用并在测试结束后收回线程。"""
    install_models(monkeypatch)
    monkeypatch.setenv("COOKIE_SECURE", "false")
    server = uvicorn.Server(
        uvicorn.Config(test_app, log_level="warning", access_log=False)
    )
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        host, port = listener.getsockname()
        worker = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        worker.start()
        try:
            deadline = monotonic() + 10
            while not server.started and worker.is_alive() and monotonic() < deadline:
                sleep(0.02)
            if not server.started:
                pytest.fail("临时 FastAPI 服务未能启动")
            yield f"http://{host}:{port}"
        finally:
            server.should_exit = True
            worker.join(timeout=10)
            assert not worker.is_alive(), "临时 FastAPI 服务未按时退出"


@pytest.fixture
def text_pdf_path(tmp_path):
    """在用例临时目录保存可读取届别的真实文字 PDF。"""
    path = tmp_path / "学生简历.pdf"
    path.write_bytes(make_pdf(b"Graduation 2026"))
    return path


@pytest.fixture
def scan_pdf():
    """生成含扫描图像且无文字层的真实 PDF。"""
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject, NumberObject

    writer = PdfWriter()
    page = writer.add_blank_page(width=100, height=100)
    image = DecodedStreamObject()
    image.update({
        NameObject("/Type"): NameObject("/XObject"),
        NameObject("/Subtype"): NameObject("/Image"),
        NameObject("/Width"): NumberObject(2),
        NameObject("/Height"): NumberObject(2),
        NameObject("/ColorSpace"): NameObject("/DeviceGray"),
        NameObject("/BitsPerComponent"): NumberObject(8),
    })
    image.set_data(bytes((255, 0, 0, 255)))
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/XObject"): DictionaryObject({NameObject("/Scan"): writer._add_object(image)}),
    })
    contents = DecodedStreamObject()
    contents.set_data(b"q 100 0 0 100 0 0 cm /Scan Do Q")
    page[NameObject("/Contents")] = writer._add_object(contents)
    data = BytesIO()
    writer.write(data)
    return data.getvalue()


@pytest.fixture
def slow_registration_commit(test_app, monkeypatch):
    """模拟数据库提交延迟，检查 201 响应只在注册事务提交后送达。"""
    connection_for_test = contextmanager(test_app.dependency_overrides[get_db])

    def delayed_connection(request: Request):
        """只延迟注册事务提交，其他请求继续使用测试库原有连接。"""
        with connection_for_test() as connection:
            yield connection
            if request.url.path == "/api/auth/register":
                sleep(0.75)

    monkeypatch.setitem(test_app.dependency_overrides, get_db, delayed_connection)


@pytest.fixture
def three_jobs(seed_job):
    """准备三个可登记排序和独立报名入口的财务测试岗位。"""
    return {
        seed_job(
            source_job_id="财务一",
            title="应收对账岗",
            salary="薪资 4000 元/月",
        ): ("应收对账岗", "薪资 4000 元/月", None),
        seed_job(
            source_job_id="财务二",
            title="结算对账岗",
            salary="薪资 5000 元/月",
            apply_url="https://example.test/apply/finance",
        ): ("结算对账岗", "薪资 5000 元/月", "https://example.test/apply/finance"),
        seed_job(
            source_job_id="财务三",
            title="总账对账岗",
            salary="薪资 6000 元/月",
        ): ("总账对账岗", "薪资 6000 元/月", None),
    }
