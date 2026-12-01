import os
from hashlib import sha256
from secrets import compare_digest, token_urlsafe

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from app.db import get_db

router = APIRouter()
hasher = PasswordHasher()


class Credentials(BaseModel):
    """保留账号和密码的原始字符，只校验非空。"""

    account: str = Field(min_length=1)
    password: str = Field(min_length=1)


def token_key(request: Request):
    """对浏览器提交的会话令牌取摘要，避免在数据库中保存原始令牌。"""
    return sha256(request.cookies.get("session", "").encode("utf-8")).digest()


def current_user_id(request: Request, db=Depends(get_db, scope="function")) -> int:
    """检查当前 Cookie 是否对应有效会话，并返回账号标识。"""
    row = db.execute("SELECT user_id FROM sessions WHERE token_key=%s AND expires_at>now()",
                     (token_key(request),)).fetchone()
    if row is None:
        raise HTTPException(401, "请先登录")
    return row[0]


@router.post("/api/auth/register", status_code=201)
def register(body: Credentials, db=Depends(get_db, scope="function")):
    """将原始账号和 Argon2id 密码摘要原子保存，并报告重名。"""
    raw = body.account.encode("utf-8")
    row = db.execute(
        "INSERT INTO accounts(account_key,account_bytes,password_hash) VALUES (%s,%s,%s) "
        "ON CONFLICT (account_key) DO NOTHING RETURNING id",
        (sha256(raw).digest(), raw, hasher.hash(body.password)),
    ).fetchone()
    if not row:
        raise HTTPException(409, "账号已存在")
    return {"id": row[0]}


@router.post("/api/auth/login", status_code=204)
def login(body: Credentials, db=Depends(get_db, scope="function")):
    """比对原始账号和密码，为当前浏览器签发独立可撤销令牌。"""
    raw = body.account.encode("utf-8")
    row = db.execute("SELECT id,account_bytes,password_hash FROM accounts WHERE account_key=%s",
                     (sha256(raw).digest(),)).fetchone()
    if not row or not compare_digest(raw, row[1]):
        raise HTTPException(401, "账号或密码有误")
    try:
        hasher.verify(row[2], body.password)
    except VerifyMismatchError:
        raise HTTPException(401, "账号或密码有误") from None
    token = token_urlsafe(32)
    db.execute("INSERT INTO sessions(token_key,user_id) VALUES (%s,%s)", (sha256(token.encode()).digest(), row[0]))
    response = Response(status_code=204)
    response.set_cookie("session", token, max_age=30 * 86400, httponly=True, samesite="lax",
                        secure=os.getenv("COOKIE_SECURE", "false").lower() == "true")
    return response


@router.post("/api/auth/logout", status_code=204)
def logout(request: Request, user_id=Depends(current_user_id), db=Depends(get_db, scope="function")):
    """删除本次登录的令牌，同时清除浏览器 Cookie。"""
    db.execute("DELETE FROM sessions WHERE token_key=%s AND user_id=%s", (token_key(request), user_id))
    response = Response(status_code=204)
    response.delete_cookie("session")
    return response


@router.get("/api/me")
def me(user_id=Depends(current_user_id)):
    """返回当前已认证账号的内部标识。"""
    return {"id": user_id}
