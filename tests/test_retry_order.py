from uuid import uuid4

import pytest

from app import models_api
from tests.model_fixtures import install_models


@pytest.mark.parametrize("newer_update", ["message", "profile", "pdf"])
def test_failed_request_cannot_overwrite_a_newer_correction(
    student, monkeypatch, db, seed_job, newer_update
):
    """学生通过对话、更正资料或确认简历之后，旧失败请求不得继续改写会话。"""
    install_models(monkeypatch)
    seed_job(title="财务 2027 岗", required_year=2027)
    client, cid = student
    chat = f"/api/chats/{cid}"
    request = {"request_id": str(uuid4()), "text": "我是2027届，只看北京财务岗"}

    def timeout(_texts):
        """在原轮写入资料后模拟模型超时。"""
        raise models_api.ModelError("timeout")

    with monkeypatch.context() as patch:
        patch.setattr(models_api, "embed", timeout)
        assert client.post(chat + "/messages", json=request).status_code == 503

    if newer_update == "message":
        newest = {"request_id": str(uuid4()), "text": "更正：我是2026届，只看北京财务岗"}
        assert client.post(chat + "/messages", json=newest).status_code == 200
    elif newer_update == "profile":
        assert client.patch(chat + "/profile", json={"fields": {"graduate_class": 2026}}).is_success
    else:
        from tests.test_resumes import make_pdf
        uploaded = client.post(
            chat + "/resumes", files={"file": ("测试.pdf", make_pdf(b"Graduation 2026"), "application/pdf")}
        )
        assert uploaded.is_success
        draft = uploaded.json()["draft_id"]
        assert client.post(f"{chat}/resumes/{draft}/confirm", json={}).is_success

    before = client.get(chat).json()
    profile_changes = db.execute(
        "SELECT count(*) FROM profile_changes WHERE chat_id = %s", (cid,)
    ).fetchone()[0]
    response = client.post(chat + "/messages", json=request)
    assert response.status_code == 409
    assert "重新发起" in response.json()["detail"]
    assert client.get(chat).json() == before
    assert before["profile"]["graduate_class"] == 2026
    assert not before["recommendations"]
    assert db.execute(
        "SELECT count(*) FROM profile_changes WHERE chat_id = %s", (cid,)
    ).fetchone()[0] == profile_changes
