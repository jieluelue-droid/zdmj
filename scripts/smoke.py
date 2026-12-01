"""从部署外部验证版本与未登录访问边界。"""
import os

import httpx


def check(client, base_url, expected_revision):
    """通过公开入口核对健康状态、SHA 及私有接口的鉴权。"""
    base = base_url.rstrip("/")
    health = client.get(base + "/healthz")
    health.raise_for_status()
    result = health.json()
    if result.get("status") != "ok" or result.get("revision") != expected_revision:
        raise RuntimeError(f"版本或就绪状态不符，期望 {expected_revision}，实得 {result}")
    if client.get(base + "/api/chats").status_code != 401:
        raise RuntimeError("未登录访问聊天接口应返回 401")


def main():
    """根据运行环境验证目标站点并以退出码报告结果。"""
    with httpx.Client(timeout=15) as client:
        check(client, os.environ["DEMO_URL"], os.environ["EXPECTED_REVISION"])
    print("公网就绪状态、提交版本和未登录鉴权均已核对。")


if __name__ == "__main__":
    main()
