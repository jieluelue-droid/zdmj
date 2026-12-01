import pytest


@pytest.mark.parametrize("account,password", [
    (" 研#究 ", " "), ("a", "x"), ("账号" * 2500, "密" * 5000),
    ("字\x00符", "含\x00空格 "),
])
def test_account_round_trip(api, account, password):
    """验证账号与密码按原样保存、唯一且退出后令牌失效。"""
    credentials = {"account": account, "password": password}
    assert api.post("/api/auth/register", json=credentials).status_code == 201
    assert api.post("/api/auth/register", json=credentials).status_code == 409
    assert api.post("/api/auth/login", json={**credentials, "password": password + "x"}).status_code == 401
    response = api.post("/api/auth/login", json=credentials)
    assert response.status_code == 204
    assert "HttpOnly" in response.headers["set-cookie"]
    assert api.get("/api/me").json()["id"] > 0
    token = api.cookies["session"]
    assert api.post("/api/auth/logout").status_code == 204
    assert api.get("/api/me", headers={"Cookie": f"session={token}"}).status_code == 401


@pytest.mark.parametrize("bad", [{"account": "", "password": "x"}, {"account": "x", "password": ""}, {}])
def test_empty_credentials(api, bad):
    """验证空输入和缺少账号或密码时的错误反馈。"""
    assert api.post("/api/auth/register", json=bad).status_code == 422


def test_protected_pages_and_case(api):
    """验证登录页公开、业务页重定向及大小写不同的账号可独立注册。"""
    for page in ("/login", "/register"):
        assert api.get(page).status_code == 200
    for page in ("/chat", "/history"):
        response = api.get(page, follow_redirects=False)
        assert response.status_code == 303
        assert response.headers["location"] == "/login"
    assert api.get("/api/me").status_code == 401
    for account in ("Test", "test", "test "):
        assert api.post("/api/auth/register", json={"account": account, "password": "p"}).status_code == 201
