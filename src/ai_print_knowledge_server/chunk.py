"""Blocks → chunks sized for search.

Sizes are in characters, at four characters per token: aim for 350 tokens,
never exceed 500; a table stays whole up to 1,500 tokens and is otherwise
split by rows with its header repeated.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal

from .parse import Block

TARGET_CHARS = 350 * 4
HARD_CHARS = 500 * 4
TABLE_CHARS = 1500 * 4


@dataclass
class Chunk:
    seq: int
    kind: Literal["text", "table", "image", "page", "note"]   # note: the owner's tags, fields and notes
    page_start: int
    page_end: int
    heading_path: str
    content: str
    asset_kind: str | None = None         # set when the chunk *is* a table or image
    asset_seq: int | None = None
    linked: list[tuple[str, int]] = field(default_factory=list)   # figures shown beside this text


def chunk_blocks(blocks: list[Block]) -> list[Chunk]:
    chunks: list[Chunk] = []
    stack: list[tuple[int, str]] = []       # (level, heading text)
    buffer: list[Block] = []
    links: list[tuple[str, int]] = []
    section = {"heading": None, "used": False}   # the heading block that opened this section

    def path() -> str:
        return " > ".join(text for _, text in stack)

    def add(kind: str, content: str, first: int, last: int, **extra) -> Chunk:
        chunk = Chunk(len(chunks), kind, first, last, path(), content, **extra)  # type: ignore[arg-type]
        chunks.append(chunk)
        section["used"] = True
        return chunk

    def flush() -> None:
        nonlocal links
        if buffer:
            chunk = add("text", "\n\n".join(b.text for b in buffer), buffer[0].page_no, buffer[-1].page_no)
            chunk.linked, links = links, []
            buffer.clear()

    def close_section() -> None:
        nonlocal links
        flush()
        heading = section["heading"]
        if heading is not None and not section["used"]:
            # A heading with nothing under it (a poster, a cover page) must still be findable.
            chunk = add("text", heading.text, heading.page_no, heading.page_no)
            chunk.linked, links = links, []

    for block in blocks:
        if block.kind == "heading":
            close_section()
            while stack and stack[-1][0] >= block.level:
                stack.pop()
            stack.append((block.level, block.text))
            section["heading"], section["used"] = block, False
        elif block.kind == "table":
            flush()
            for piece in _split_table(block.text):
                add("table", piece, block.page_no, block.page_no, asset_kind="table", asset_seq=block.ref_seq)
        elif block.kind == "page":
            # A page the vision model read: its own chunks, tied to the picture of the page.
            flush()
            for piece in _split_text(block.text):
                add("page", piece, block.page_no, block.page_no, asset_kind="page", asset_seq=block.ref_seq)
        elif block.kind == "figure" and block.ref_seq is None:
            continue
        else:
            if block.kind == "figure":
                # The picture is linked to the text around it; words read inside it are searchable there.
                links.append(("figure", block.ref_seq))
            for piece in _split_text(block.text):
                size = sum(len(b.text) + 2 for b in buffer)
                if buffer and size + len(piece) > TARGET_CHARS:
                    flush()
                buffer.append(Block("text", 0, piece, block.page_no, None))
    close_section()
    if links and chunks:
        chunks[-1].linked.extend(links)
    return chunks


def _split_text(text: str) -> list[str]:
    """Pieces of at most HARD_CHARS, cut at sentence ends, then spaces, then anywhere."""
    text = text.strip()
    pieces = []
    while len(text) > HARD_CHARS:
        window = text[:HARD_CHARS]
        cut = max(window.rfind(". "), window.rfind("! "), window.rfind("? "), window.rfind("\n"))
        if cut >= HARD_CHARS // 2:
            cut += 1
        else:
            cut = window.rfind(" ")
            if cut < HARD_CHARS // 2:
                cut = HARD_CHARS
        pieces.append(text[:cut].strip())
        text = text[cut:].strip()
    if text:
        pieces.append(text)
    return pieces


def _split_table(markdown: str) -> list[str]:
    if len(markdown) <= TABLE_CHARS:
        return [markdown]
    lines = markdown.splitlines()
    has_rule = len(lines) > 1 and re.fullmatch(r"\|?[\s:|-]+\|?", lines[1]) is not None
    header = lines[: 2 if has_rule else 1]
    head_len = sum(len(line) + 1 for line in header)
    pieces, rows, size = [], [], head_len
    for row in lines[len(header):]:
        if rows and size + len(row) + 1 > TABLE_CHARS:
            pieces.append("\n".join(header + rows))
            rows, size = [], head_len
        rows.append(row[: TABLE_CHARS - head_len - 1])
        size += len(row) + 1
    if rows:
        pieces.append("\n".join(header + rows))
    return pieces
