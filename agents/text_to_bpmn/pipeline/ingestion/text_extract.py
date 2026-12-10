"""The readable text of an uploaded document, for showing and editing before it is processed.

Supports plain text, markdown, PDF and Word. Word headings, lists and tables come out as markdown,
which :class:`~.markdown_loader.MarkdownLoader` turns back into structure. Anything else, and any
file that is not what its extension says, raises :class:`UnreadableDocument` with a message fit
for the user.
"""
from __future__ import annotations

import io
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from .base import BlockType, Document
from .docx_loader import DocxLoader

SUPPORTED = (".txt", ".md", ".pdf", ".doc", ".docx")
_OLE = bytes.fromhex("d0cf11e0a1b11ae1")  # how a Word 97-2003 file starts
_CONVERT_TIMEOUT_S = 60


class UnreadableDocument(ValueError):
    """The file cannot be turned into text; the message says why."""


def extract_text(name: str, data: bytes) -> str:
    """The text of the file called ``name``."""
    suffix = Path(name).suffix.lower()
    if suffix not in SUPPORTED:
        raise UnreadableDocument(
            f"{suffix or 'Files without an extension'} is not supported. Use {', '.join(SUPPORTED)}.")
    if suffix in (".txt", ".md"):
        text = _plain(data)
    elif suffix == ".pdf":
        text = _pdf(data)
    elif data.startswith(b"PK"):  # Word also saves the newer format under the old extension
        text = _docx(data)
    elif suffix == ".doc" and data.startswith(_OLE):
        text = _doc(data)
    else:
        raise UnreadableDocument("This is not a readable Word document.")
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\f", "\n\n").strip()
    if not text:
        raise UnreadableDocument("No text was found in this file."
                                 + (" It may be a scan (images of pages)." if suffix == ".pdf" else ""))
    return text


def _plain(data: bytes) -> str:
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        try:
            return data.decode("utf-16")
        except UnicodeDecodeError as exc:
            raise UnreadableDocument("This is not a text file.") from exc
    if b"\0" in data or data.startswith(b"%PDF-"):
        raise UnreadableDocument("This is not a text file.")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")  # older Windows text files


def _pdf(data: bytes) -> str:
    try:
        from pypdf import PdfReader  # noqa: PLC0415 - optional dep
    except ImportError as exc:  # pragma: no cover - optional dep
        raise UnreadableDocument("Reading PDF files requires 'pypdf' (`pip install .[ingestion]`).") from exc
    if b"%PDF-" not in data[:1024]:
        raise UnreadableDocument("This is not a PDF file.")
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted and not reader.decrypt(""):
            raise UnreadableDocument("This PDF is protected with a password.")
        pages = [_pdf_page(page) for page in reader.pages]
    except UnreadableDocument:
        raise
    except Exception as exc:  # noqa: BLE001 - pypdf raises many types on damaged files
        raise UnreadableDocument("This PDF could not be read; it may be damaged.") from exc
    text = "\n\n".join(p for p in pages if p)
    return re.sub(r"\n(?:[ \t]*\n){2,}", "\n\n", re.sub(r"[ \t]+\n", "\n", text))


def _pdf_page(page) -> str:
    text = page.extract_text() or ""
    lines = [line for line in text.splitlines() if line.strip()]
    single = sum(len(line.split()) == 1 for line in lines)
    if len(lines) >= 20 and single > len(lines) / 2:
        # Some generators (Google Docs) place every word separately, which comes out as one word per
        # line. Layout mode rebuilds the lines from positions; it is not the default because it would
        # run the columns of a multi-column page together.
        layout = page.extract_text(extraction_mode="layout") or ""
        text = "\n".join(re.sub(r"(?<=\S)[ \t]{2,}", " ", line) for line in layout.splitlines())
    text = text.replace("\u200b", "")  # zero-width spaces
    return text.strip("\n").rstrip()


def _docx(data: bytes) -> str:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "document.docx"
        path.write_bytes(data)
        return _load_docx(path)


def _load_docx(path: Path) -> str:
    try:
        return _markdown(DocxLoader().load(path))
    except ValueError as exc:
        raise UnreadableDocument("This is not a readable Word document.") from exc


def _doc(data: bytes) -> str:
    """Word 97-2003: there is no Python reader, so use a converter installed on this machine."""
    with tempfile.TemporaryDirectory() as tmp:
        source = Path(tmp) / "document.doc"
        source.write_bytes(data)
        office = shutil.which("soffice") or shutil.which("libreoffice")
        if office:  # preferred: keeps headings, lists and tables
            # A profile of its own, so it also works while LibreOffice is open.
            _convert([office, f"-env:UserInstallation={(Path(tmp) / 'profile').as_uri()}", "--headless",
                      "--convert-to", "docx", "--outdir", tmp, str(source)])
            converted = Path(tmp) / "document.docx"
            if converted.is_file():
                return _load_docx(converted)
            raise UnreadableDocument("This Word document could not be read.")
        for tool, command in (("catdoc", ["-w", "-d", "utf-8"]), ("antiword", ["-w", "0", "-m", "UTF-8.txt"])):
            if shutil.which(tool):
                return _convert([tool, *command, str(source)]).decode("utf-8", errors="replace")
    raise UnreadableDocument("Reading .doc files requires LibreOffice, catdoc or antiword on the server. "
                             "Save the file as .docx or .pdf instead.")


def _convert(command: list[str]) -> bytes:
    try:
        return subprocess.run(command, capture_output=True, check=True, timeout=_CONVERT_TIMEOUT_S).stdout
    except (subprocess.SubprocessError, OSError) as exc:
        raise UnreadableDocument("This Word document could not be read.") from exc


def _markdown(document: Document) -> str:
    parts: list[str] = []
    previous = None
    for block in document.blocks:
        is_item = block.type == BlockType.LIST_ITEM
        text = {BlockType.HEADING: f"{'#' * block.level} {block.text}",
                BlockType.LIST_ITEM: f"- {block.text}"}.get(block.type, block.text)
        if parts:
            parts.append("\n" if is_item and previous == BlockType.LIST_ITEM else "\n\n")
        parts.append(text)
        previous = block.type
    return "".join(parts)
