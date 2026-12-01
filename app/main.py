import os

import psycopg
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app import auth, chats, resumes
from app.db import ROOT, get_db

app = FastAPI(title="央国企求职助手", docs_url=None, redoc_url=None)
app.include_router(auth.router)
app.include_router(chats.router)
app.include_router(resumes.router)
templates = Jinja2Templates(directory=ROOT / "web/templates")
app.mount("/static", StaticFiles(directory=ROOT / "web/static"), name="static")


@app.exception_handler(psycopg.OperationalError)
async def database_unavailable(request: Request, error: psycopg.OperationalError):
    """数据库失联时向客户端返回暂不可用状态。"""
    return JSONResponse({"detail": "数据库暂不可用"}, status_code=503)


@app.get("/healthz")
def health(db=Depends(get_db, scope="function")):
    """核实数据库、pgvector 和应用迁移是否就绪，报告部署提交。"""
    ready = db.execute("SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname='vector') "
                       "AND to_regclass('accounts') IS NOT NULL AND to_regclass('resume_drafts') IS NOT NULL").fetchone()[0]
    if not ready:
        raise HTTPException(503, "数据库扩展或业务表尚未就绪")
    return {"status": "ok", "revision": os.getenv("APP_REVISION", "development")}


@app.get("/")
def home():
    """从网站首页进入求职会话。"""
    return RedirectResponse("/chat", status_code=303)


@app.get("/login")
@app.get("/register")
def auth_page(request: Request):
    """渲染与当前路径对应的登录或注册表单。"""
    return templates.TemplateResponse(request=request, name="auth.html",
                                      context={"registering": request.url.path == "/register"})


@app.get("/chat")
@app.get("/history")
def chat_page(request: Request, db=Depends(get_db, scope="function")):
    """验证登录后打开当前账号的聊天工作区或历史记录。"""
    try:
        auth.current_user_id(request, db)
    except HTTPException as error:
        if error.status_code == 401:
            return RedirectResponse("/login", status_code=303)
        raise
    return templates.TemplateResponse(request=request, name="chat.html",
                                      context={"history": request.url.path == "/history"})
