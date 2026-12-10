"""The document library uploads, finds, and loads documents idempotently."""
import pytest

from agents.regulatory_docs.library import DocumentLibrary

MD = """# Data Protection Act

## Article 5
The controller shall process personal data lawfully.

## Article 6
Processing is lawful only if the data subject has given consent.
"""


def test_add_from_text_stores_and_parses(tmp_path):
    lib = DocumentLibrary(tmp_path)
    rec = lib.add_from_text(MD, title="DPA")
    assert rec.title == "DPA"
    assert rec.kind == "text"
    assert rec.n_blocks > 0 and rec.n_chars == len(MD)
    assert "Data Protection Act" in rec.preview
    # Files written under <root>/<doc_id>/
    assert (tmp_path / rec.doc_id / "document.json").is_file()
    assert (tmp_path / rec.doc_id / "meta.json").is_file()
    # Parsed structure is retrievable with section locations preserved.
    doc = lib.load_document(rec.doc_id)
    assert any(b.location.section for b in doc.blocks)


def test_upload_is_idempotent_by_content(tmp_path):
    lib = DocumentLibrary(tmp_path)
    r1 = lib.add_from_text(MD, title="DPA")
    r2 = lib.add_from_text(MD, title="DPA again")
    assert r1.doc_id == r2.doc_id
    assert r2.title == "DPA"  # existing record returned unchanged
    assert len(lib.find()) == 1


def test_empty_text_rejected(tmp_path):
    lib = DocumentLibrary(tmp_path)
    with pytest.raises(ValueError):
        lib.add_from_text("   ")


def test_find_filters_by_query(tmp_path):
    lib = DocumentLibrary(tmp_path)
    lib.add_from_text(MD, title="Data Protection Act")
    lib.add_from_text("# Tax Code\nTaxpayers must file annually.", title="Tax Code")
    assert len(lib.find()) == 2
    hits = lib.find("tax")
    assert len(hits) == 1 and hits[0].title == "Tax Code"
    assert lib.find("nonexistent-term") == []


def test_add_from_path_markdown(tmp_path):
    src = tmp_path / "reg.md"
    src.write_text(MD, encoding="utf-8")
    lib = DocumentLibrary(tmp_path / "lib")
    rec = lib.add_from_path(src)
    assert rec.kind == "markdown"
    assert rec.source_document == "reg.md"
    assert lib.load_document(rec.doc_id).id == rec.doc_id


def test_record_vectorization_updates_meta(tmp_path):
    lib = DocumentLibrary(tmp_path)
    rec = lib.add_from_text(MD, title="DPA")
    updated = lib.record_vectorization(rec.doc_id, {"collection": "c", "cluster": "memory", "dimension": 8, "points": 3})
    assert updated.vectorized is True
    assert updated.vectorizations[0]["collection"] == "c"
    # Re-recording the same collection replaces rather than duplicates.
    again = lib.record_vectorization(rec.doc_id, {"collection": "c", "cluster": "memory", "dimension": 8, "points": 4})
    assert len([v for v in again.vectorizations if v["collection"] == "c"]) == 1
    assert again.vectorizations[-1]["points"] == 4


def test_get_missing_raises(tmp_path):
    lib = DocumentLibrary(tmp_path)
    with pytest.raises(KeyError):
        lib.get("deadbeef")


def test_delete_removes_the_document(tmp_path):
    lib = DocumentLibrary(tmp_path)
    keep = lib.add_from_text("# Tax Code\nFile annually.")
    rec = lib.add_from_text(MD, title="DPA")
    assert lib.delete(rec.doc_id).title == "DPA"
    assert not (tmp_path / rec.doc_id).exists()
    assert [r.doc_id for r in lib.find()] == [keep.doc_id]
    for bad in (rec.doc_id, "..", "", "../" + keep.doc_id):
        with pytest.raises(KeyError):
            lib.delete(bad)


def test_reupload_replaces_a_temporary_file_name_only(tmp_path):
    src = tmp_path / "x.md"
    src.write_text(MD, encoding="utf-8")
    lib = DocumentLibrary(tmp_path / "lib")
    lib.add_from_path(src, name="tmp89d5v4lu.md")
    healed = lib.add_from_path(src, name="reg.md")
    assert healed.title == lib.get(healed.doc_id).title == "reg.md"
    assert lib.load_document(healed.doc_id).source_document == "reg.md"
    assert lib.add_from_path(src, name="other.md").title == "reg.md"  # a real name is kept


_W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


def _docx(path, body):
    import zipfile

    with zipfile.ZipFile(path, "w") as z:
        z.writestr("word/styles.xml", f'<w:styles {_W}><w:style w:styleId="Kop1">'
                                      '<w:name w:val="heading 1"/></w:style></w:styles>')
        z.writestr("word/document.xml", f"<w:document {_W}><w:body>{body}</w:body></w:document>")


def test_add_from_path_docx(tmp_path):
    def run(t):
        return f"<w:r><w:t>{t}</w:t></w:r>"

    src = tmp_path / "reg.docx"
    _docx(src, f'<w:p><w:pPr><w:pStyle w:val="Kop1"/></w:pPr>{run("Article 5")}</w:p>'
               f'<w:p>{run("The controller ")}<w:del><w:r><w:delText>old</w:delText></w:r></w:del>{run("shall comply.")}</w:p>'
               f'<w:p><w:pPr><w:numPr/></w:pPr>{run("item")}</w:p>'
               f'<w:tbl><w:tr><w:tc><w:p>{run("a")}</w:p></w:tc><w:tc><w:p>{run("b")}</w:p></w:tc></w:tr></w:tbl>')
    lib = DocumentLibrary(tmp_path / "lib")
    rec = lib.add_from_path(src, name="Regulation.docx")
    assert (rec.kind, rec.title) == ("docx", "Regulation.docx")
    blocks = lib.load_document(rec.doc_id).blocks
    assert [(b.type.value, b.text) for b in blocks] == [
        ("heading", "Article 5"), ("paragraph", "The controller shall comply."),
        ("list_item", "item"), ("table", "| a | b |")]
    assert all(b.location.section == "Article 5" for b in blocks)


def test_unreadable_files_are_refused(tmp_path):
    lib = DocumentLibrary(tmp_path / "lib")
    broken, empty = tmp_path / "broken.docx", tmp_path / "empty.docx"
    broken.write_bytes(b"not a zip")
    _docx(empty, "<w:p/>")
    with pytest.raises(ValueError, match="readable"):
        lib.add_from_path(broken)
    with pytest.raises(ValueError, match="No text"):
        lib.add_from_path(empty)
    assert lib.find() == []
