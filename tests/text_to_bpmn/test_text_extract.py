"""Uploaded documents become readable text; anything else is refused with a clear message."""
from __future__ import annotations

import io
import shutil
import subprocess
import zipfile

import pytest
from fastapi.testclient import TestClient

import agents.text_to_bpmn.demo.main as api
from agents.text_to_bpmn.pipeline.ingestion import text_extract
from agents.text_to_bpmn.pipeline.ingestion.text_extract import UnreadableDocument, extract_text


def make_pdf(text: str) -> bytes:
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode() if text else b""
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
               b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
               b"/Resources << /Font << /F1 5 0 R >> >> >>",
               b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream),
               b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offsets = b"%PDF-1.4\n", []
    for i, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (i, body)
    xref = len(out)
    out += b"xref\n0 6\n0000000000 65535 f \n" + b"".join(b"%010d 00000 n \n" % o for o in offsets)
    return out + b"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF" % xref


def make_docx() -> bytes:
    w = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'

    def p(text, props=""):
        return f"<w:p><w:pPr>{props}</w:pPr><w:r><w:t>{text}</w:t></w:r></w:p>"

    body = p("Intake", '<w:pStyle w:val="Kop1"/>') + p("The clerk checks:") + p("name", "<w:numPr/>") + p("age", "<w:numPr/>")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("word/styles.xml", f'<w:styles {w}><w:style w:styleId="Kop1"><w:name w:val="heading 1"/></w:style></w:styles>')
        z.writestr("word/document.xml", f"<w:document {w}><w:body>{body}</w:body></w:document>")
    return buf.getvalue()


@pytest.mark.parametrize("data", ["Zaak één".encode(), b"\xef\xbb\xbf" + "Zaak één".encode(),
                                  "Zaak één".encode("cp1252"), "Zaak één".encode("utf-16")])
def test_plain_text_in_common_encodings(data):
    assert extract_text("a.TXT", data) == "Zaak één"
    assert extract_text("a.md", data) == "Zaak één"


def test_pdf():
    pytest.importorskip("pypdf")
    assert extract_text("a.pdf", make_pdf("The clerk checks stock.")) == "The clerk checks stock."
    with pytest.raises(UnreadableDocument, match="scan"):
        extract_text("a.pdf", make_pdf(""))


@pytest.mark.parametrize("name", ["a.docx", "a.doc"])  # .doc: the newer format under the old extension
def test_docx_becomes_markdown(name):
    assert extract_text(name, make_docx()) == "# Intake\n\nThe clerk checks:\n\n- name\n- age"


@pytest.mark.skipif(not shutil.which("soffice"), reason="LibreOffice is not installed")
def test_word_97_doc(tmp_path):
    (tmp_path / "in.txt").write_text("The clerk checks één order.", encoding="utf-8")
    subprocess.run(["soffice", f"-env:UserInstallation={(tmp_path / 'p').as_uri()}", "--headless",
                    "--infilter=Text (encoded):UTF8", "--convert-to", "doc:MS Word 97", "--outdir", str(tmp_path),
                    str(tmp_path / "in.txt")], check=True, capture_output=True, timeout=120)
    data = (tmp_path / "in.doc").read_bytes()
    assert data.startswith(text_extract._OLE)
    assert extract_text("in.doc", data) == "The clerk checks één order."


def test_doc_without_a_converter_says_what_to_do(monkeypatch):
    monkeypatch.setattr(text_extract.shutil, "which", lambda name: None)
    with pytest.raises(UnreadableDocument, match="Save the file as .docx or .pdf"):
        extract_text("a.doc", text_extract._OLE + b"rest")


@pytest.mark.parametrize("name, data", [
    ("a.json", b"{}"), ("a.png", b"\x89PNG"), ("noextension", b"text"), ("a.markdown", b"text"),
    ("a.txt", make_pdf("x")), ("a.txt", b"\0\1\2"), ("a.pdf", b"just text"), ("a.pdf", b"%PDF-1.4 broken"),
    ("a.doc", b"<html>"), ("a.docx", b"PK broken"), ("a.docx", text_extract._OLE), ("a.txt", b"  \n"),
])
def test_other_files_are_refused(name, data):
    with pytest.raises(UnreadableDocument):
        extract_text(name, data)


def test_upload_endpoint(monkeypatch):
    client = TestClient(api.app)
    ok = client.post("/api/extract_text", params={"name": "é.md"}, content="# Één".encode())
    assert ok.status_code == 200 and ok.json()["text"] == "# Één"
    assert ok.json()["name"] == "é.md" and "too little text" in ok.json()["check"]["errors"][0]
    bad = client.post("/api/extract_text", params={"name": "a.json"}, content=b"{}")
    assert bad.status_code == 422 and ".json is not supported" in bad.json()["detail"]
    monkeypatch.setattr(api, "MAX_UPLOAD_BYTES", 10)
    assert client.post("/api/extract_text", params={"name": "a.txt"}, content=b"x" * 11).status_code == 413


def test_pdf_with_separately_placed_words_is_read_in_lines():
    pytest.importorskip("pypdf")

    class Page:
        def extract_text(self, extraction_mode="plain"):
            if extraction_mode == "layout":
                return "The clerk  checks\n    1.   stock\n"
            return "\n \n".join(["word"] * 40)

    assert text_extract._pdf_page(Page()) == "The clerk checks\n    1. stock"
