"""Word (.docx) loader behind the same :class:`DocumentLoader` abstraction.

A .docx is a zip of XML parts, so the standard library is enough: the body of
``word/document.xml`` is read in order into headings, paragraphs, list items and tables.
Word stores no page or line numbers, so blocks are located by their heading path only.
Footnotes, headers and footers are not read.
"""
from __future__ import annotations

import re
import zipfile
from pathlib import Path
from xml.etree import ElementTree

from .base import Block, BlockType, Document, DocumentLoader, Location

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_FALLBACK = "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback"
# Style *names* are stored in English whatever Word's language (the ids are not: Dutch "Kop1").
_HEADING = re.compile(r"^heading (\d)$", re.IGNORECASE)
_MAX_PART_BYTES = 100 * 1024 * 1024  # a small zip can expand enormously


class DocxLoader(DocumentLoader):
    def can_load(self, path: Path) -> bool:
        return path.suffix.lower() == ".docx"

    def load(self, path: Path) -> Document:
        path = Path(path)
        try:
            with zipfile.ZipFile(path) as archive:
                body = _part(archive, "word/document.xml").find(f"{_W}body")
                headings = _heading_levels(archive)
        except (zipfile.BadZipFile, KeyError, ElementTree.ParseError) as exc:
            raise ValueError(f"Not a readable .docx file: {path.name}") from exc

        blocks: list[Block] = []
        heading_stack: list[tuple[int, str]] = []

        def add(kind: BlockType, text: str, level: int = 0) -> None:
            section = " > ".join(title for _, title in heading_stack)
            blocks.append(Block(id=f"{path.stem}-b{len(blocks) + 1}", type=kind, text=text, level=level,
                                location=Location(section=section)))

        for element in _blocks_of(body):
            if element.tag == f"{_W}tbl":
                table = _table(element)
                if table:
                    add(BlockType.TABLE, table)
                continue
            text = _text(element)
            if not text:
                continue
            style = element.find(f"{_W}pPr/{_W}pStyle")
            level = headings.get(style.get(f"{_W}val")) if style is not None else None
            if level:
                while heading_stack and heading_stack[-1][0] >= level:
                    heading_stack.pop()
                heading_stack.append((level, text))
                add(BlockType.HEADING, text, level)
            elif element.find(f"{_W}pPr/{_W}numPr") is not None:
                add(BlockType.LIST_ITEM, text)
            else:
                add(BlockType.PARAGRAPH, text)

        return Document(id=path.stem, source_document=path.name,
                        text="\n\n".join(b.text for b in blocks), blocks=blocks)


def _part(archive: zipfile.ZipFile, name: str) -> ElementTree.Element:
    if archive.getinfo(name).file_size > _MAX_PART_BYTES:
        raise ValueError(f"{name} is too large to read.")
    return ElementTree.fromstring(archive.read(name))


def _heading_levels(archive: zipfile.ZipFile) -> dict[str | None, int]:
    """Style id -> heading level, for the built-in heading styles."""
    if "word/styles.xml" not in archive.namelist():
        return {}
    levels: dict[str | None, int] = {}
    for style in _part(archive, "word/styles.xml").iter(f"{_W}style"):
        name = style.find(f"{_W}name")
        match = _HEADING.match(name.get(f"{_W}val") or "") if name is not None else None
        if match:
            levels[style.get(f"{_W}styleId")] = int(match.group(1))
    return levels


def _blocks_of(parent: ElementTree.Element | None):
    """Paragraphs and tables in order, looking inside wrappers such as content controls."""
    for child in parent if parent is not None else ():
        if child.tag in (f"{_W}p", f"{_W}tbl"):
            yield child
        elif child.tag != _FALLBACK:
            yield from _blocks_of(child)


def _text(element: ElementTree.Element) -> str:
    parts: list[str] = []

    def walk(node: ElementTree.Element) -> None:
        for child in node:
            if child.tag == f"{_W}t":
                parts.append(child.text or "")
            elif child.tag in (f"{_W}tab", f"{_W}br", f"{_W}cr", f"{_W}p"):
                parts.append(" ")
                walk(child)
            elif child.tag not in (_FALLBACK, f"{_W}pPr"):
                walk(child)

    walk(element)
    return " ".join("".join(parts).split())


def _table(table: ElementTree.Element) -> str:
    rows = []
    for row in table.findall(f"{_W}tr"):
        cells = [_text(cell) for cell in row.findall(f"{_W}tc")]
        if any(cells):
            rows.append("| " + " | ".join(cells) + " |")
    return "\n".join(rows)
