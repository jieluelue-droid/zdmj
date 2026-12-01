from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.auth import current_user_id
from app.db import get_db

router = APIRouter(prefix="/api/chats")


class Profile(BaseModel):
    """规定已确认资料的字段和数据类型。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    degree: str | None = None
    major: str | None = None
    graduate_class: int | None = None
    certificates: dict[str, bool | int | float | str] | None = None
    experience_years: int | float | None = None
    experiences: list[str] | None = None
    direction: str | None = None
    required_cities: list[str] | None = None
    preferred_cities: list[str] | None = None
    student_status: bool | None = None
    days_per_week: int | None = Field(default=None, ge=0, le=7)
    office_proficiency: bool | None = None
    self_assessments: dict[str, bool] | None = None


class ProfilePatch(BaseModel):
    """接收学生逐项核对后的资料。"""

    fields: dict


def validate_fields(fields):
    """严格校验资料类型，拒绝无法用于资格复核的字段。"""
    try:
        return Profile.model_validate(fields).model_dump(exclude_none=True)
    except ValidationError as error:
        raise HTTPException(422, "资料字段或类型有误") from error


def owned_chat(db, user_id: int, cid: UUID, *, lock=False):
    """按所有者读取会话，写操作可锁定会话以保持顺序。"""
    query = "SELECT id,title,profile FROM chats WHERE id=%s AND user_id=%s"
    row = db.execute(query + (" FOR UPDATE" if lock else ""), (cid, user_id)).fetchone()
    if not row:
        raise HTTPException(404, "会话不存在")
    return dict(zip(("id", "title", "profile"), row))


def save_fields(db, user_id, cid, fields, extracts):
    """原子合并本次确认字段，保留来源和以前的更正。"""
    fields = validate_fields(fields)
    current = owned_chat(db, user_id, cid, lock=True)
    if not fields:
        return current["profile"]
    db.execute("INSERT INTO profile_changes(chat_id,fields,extracts) VALUES (%s,%s,%s)",
               (cid, Jsonb(fields), Jsonb(extracts)))
    return db.execute(
        "UPDATE chats SET profile=profile || %s,updated_at=clock_timestamp() "
        "WHERE id=%s AND user_id=%s RETURNING profile",
        (Jsonb(fields), cid, user_id),
    ).fetchone()[0]


@router.post("", status_code=201)
def create_chat(user_id=Depends(current_user_id), db=Depends(get_db, scope="function")):
    """创建只属于当前账号的新会话。"""
    cid = uuid4()
    db.execute("INSERT INTO chats(id,user_id) VALUES (%s,%s)", (cid, user_id))
    return {"id": cid}


@router.get("")
def list_chats(user_id=Depends(current_user_id), db=Depends(get_db, scope="function")):
    """按最后活动时间列出本账号的会话。"""
    rows = db.execute("SELECT id,title,updated_at FROM chats WHERE user_id=%s ORDER BY updated_at DESC,id",
                      (user_id,))
    return [dict(zip(("id", "title", "updated_at"), row)) for row in rows]


@router.get("/{cid}")
def get_chat(cid: UUID, user_id=Depends(current_user_id), db=Depends(get_db, scope="function")):
    """恢复会话原文、已确认资料以及推荐时的卡片顺序。"""
    chat = owned_chat(db, user_id, cid)
    rows = db.execute(
        "SELECT m.id,m.turn_id,m.role,m.content FROM messages m JOIN turns t ON t.id=m.turn_id "
        "WHERE t.chat_id=%s ORDER BY t.id,m.id", (cid,),
    )
    chat["messages"] = [dict(zip(("id", "turn_id", "role", "content"), row)) for row in rows]
    rows = db.execute("SELECT id,job_ids,cards FROM recommendations WHERE chat_id=%s ORDER BY id", (cid,))
    chat["recommendations"] = [dict(zip(("id", "job_ids", "cards"), row)) for row in rows]
    return chat


@router.patch("/{cid}/profile")
def patch_profile(cid: UUID, body: ProfilePatch, user_id=Depends(current_user_id), db=Depends(get_db, scope="function")):
    """保存学生手工更正的字段，记录本人填写的值。"""
    owned_chat(db, user_id, cid)
    return save_fields(db, user_id, cid, body.fields, body.fields)


class ChatMessage(BaseModel):
    """用幂等请求编号关联用户提交的原文。"""
    request_id: UUID
    text: str


@router.post("/{cid}/messages")
def send_message(cid: UUID, body: ChatMessage, user_id=Depends(current_user_id), db=Depends(get_db, scope="function")):
    """执行完整对话轮，模型故障返回可重试的 HTTP 状态。"""
    from app.assistant.graph import run_turn
    if not body.text.strip():
        raise HTTPException(422, "消息不能为空")
    result = run_turn(db, user_id, cid, body.request_id, body.text)
    return JSONResponse(result, status_code=503 if result["kind"] == "retryable_error" else 200)
