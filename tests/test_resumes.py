from io import BytesIO

import pytest


def make_pdf(content=None):
    """以真实 PDF 字体和内容流生成可复制文本或空白样本。"""
    from pypdf import PdfWriter
    from pypdf.generic import DictionaryObject, NameObject, DecodedStreamObject
    writer = PdfWriter()
    page = writer.add_blank_page(width=500, height=700)
    if content:
        font = DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
                                 NameObject("/BaseFont"): NameObject("/Helvetica")})
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})})
        stream = DecodedStreamObject()
        stream.set_data(b"BT /F1 14 Tf 20 600 Td (" + content + b") Tj ET")
        page[NameObject("/Contents")] = writer._add_object(stream)
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


def test_pdf_needs_confirmation(student, monkeypatch):
    """核对提取与确认分离，允许在确认前更正年份。"""
    from tests.model_fixtures import install_models
    install_models(monkeypatch)
    client, cid = student
    base = f"/api/chats/{cid}"
    draft = client.post(base + "/resumes", files={"file": ("cv.pdf", make_pdf(b"Graduation 2027"), "application/pdf")})
    assert draft.status_code == 200, draft.text
    data = draft.json()
    assert data["fields"]["graduate_class"] == 2027 and data["extracts"]["graduate_class"]
    assert client.get(base).json()["profile"] == {}
    confirm = client.post(f"{base}/resumes/{data['draft_id']}/confirm", json={"fields": {"graduate_class": 2026}})
    assert confirm.json()["graduate_class"] == 2026


@pytest.mark.parametrize("raw,status,detail", [(b"PNG fake", 415, "format"), (b"%PDF-broken", 422, "damaged_pdf"),
                                              (None, 422, "no_text")])
def test_invalid_pdf_keeps_profile(student, raw, status, detail):
    """不同上传故障有独立可恢复状态，已有资料不受影响。"""
    client, cid = student
    result = client.post(f"/api/chats/{cid}/resumes", files={"file": ("cv.pdf", raw or make_pdf())})
    assert result.status_code == status
    assert result.json()["detail"] == detail
