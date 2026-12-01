import os
from pathlib import Path

import psycopg
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")


def connect():
    """使用运行环境配置建立业务数据库连接。"""
    return psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=7)


def get_db():
    """在同一个请求内共享事务，成功后提交，发生异常时回滚。"""
    with connect() as db:
        yield db
