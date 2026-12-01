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
