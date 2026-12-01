import os
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql

from app.db import get_db
from app.main import app
from app.migrate import migrate
from tests.job_fixtures import seed_job  # noqa: F401


@pytest.fixture
def schema():
    """为每个测试创建独立 schema，并明确使用测试库连接。"""
    dsn = os.environ["TEST_DATABASE_URL"]
    if psycopg.conninfo.conninfo_to_dict(dsn).get("dbname") == psycopg.conninfo.conninfo_to_dict(os.environ["DATABASE_URL"]).get("dbname"):
        raise RuntimeError("测试数据库名必须独立于业务库")
    name = "test_" + uuid4().hex
    with psycopg.connect(dsn, autocommit=True) as admin:
        admin.execute("CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public")
        admin.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(name)))
        try:
            with psycopg.connect(dsn, options=f"-csearch_path={name},public") as setup:
                migrate(setup)
            yield dsn, name
        finally:
            admin.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(name)))


@pytest.fixture
def db(schema):
    """提供当前测试专用的自动提交连接，供造数和断言跨请求读取。"""
    dsn, name = schema
    with psycopg.connect(dsn, options=f"-csearch_path={name},public", autocommit=True) as connection:
        yield connection


@pytest.fixture
def test_app(schema):
    """把每个 HTTP 请求接入当前测试的 schema 并保留真实事务边界。"""
    dsn, name = schema

    def test_connection():
        """建立与当前测试数据隔离的请求事务。"""
        with psycopg.connect(dsn, options=f"-csearch_path={name},public") as connection:
            yield connection

    app.dependency_overrides[get_db] = test_connection
    try:
        yield app
    finally:
        app.dependency_overrides.pop(get_db, None)


@pytest.fixture
def api(test_app):
    """提供持有独立 Cookie 的普通测试客户端。"""
    with TestClient(test_app) as client:
        yield client


def sign_in(client, account):
    """用模拟账号完成注册与登录。"""
    credentials = {"account": account, "password": "测试密码"}
    assert client.post("/api/auth/register", json=credentials).status_code == 201
    assert client.post("/api/auth/login", json=credentials).status_code == 204


@pytest.fixture
def two_users(api, test_app):
    """同时提供两个 Cookie 相互独立的已登录客户端。"""
    with TestClient(test_app) as other:
        sign_in(api, "学生甲")
        sign_in(other, "学生乙")
        yield api, other


@pytest.fixture
def student(api):
    """返回已登录学生的客户端和新会话 ID。"""
    sign_in(api, "应届生")
    return api, api.post("/api/chats").json()["id"]
