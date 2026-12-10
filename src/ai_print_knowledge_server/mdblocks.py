"""Edited Markdown read back into blocks, and the page markers of the text editor."""

from __future__ import annotations

import re
from markdown_it import MarkdownIt

from .parse import Block

Section = tuple[int, int, str]

_PAGE_MARKER = re.compile(r"^<!--\s*page\s+(\d+)\s*-->$")
_PAGES_MARKER = re.compile(r"^<!--\s*pages\s+(\d+)-(\d+)\s*-->$")
_PICTURE_LINK = re.compile(r"^\s*!\[[^\]\n]*\]\(asset://(\d{8}T\d{6}Z-[0-9a-f]{8})-f(\d{4})\)\s*$")


def markdown_to_blocks(
    text: str,
    page_no: int,
    *,
    job_id: str,
    tables: dict[int, str],
) -> list[Block]:
    """Parse Markdown into a list of Block objects for one page."""
    if not text.strip():
        return []

    md = MarkdownIt("commonmark", {"html": False}).enable("table")
    tokens = md.parse(text)
    lines = text.splitlines()

    def source(start: int, end: int) -> str:
        return "\n".join(lines[start:end]).rstrip()

    blocks: list[Block] = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok.level != 0:
            i += 1
            continue

        if tok.type == "heading_open":
            level = int(tok.tag[1])
            inline = tokens[i + 1]
            blocks.append(Block("heading", level, inline.content, page_no, None))
            i += 2
        elif tok.type == "paragraph_open":
            inline = tokens[i + 1]
            src = source(tok.map[0], tok.map[1])
            m = _PICTURE_LINK.match(src)
            if m and m.group(1) == job_id:
                blocks.append(Block("figure", 0, "", page_no, int(m.group(2))))
            else:
                blocks.append(Block("text", 0, src, page_no, None))
            i += 2
        elif tok.type == "table_open":
            src = source(tok.map[0], tok.map[1])
            ref_seq: int | None = None
            for k, v in tables.items():
                if v.strip() == src.strip():
                    ref_seq = k
                    break
            blocks.append(Block("table", 0, src, page_no, ref_seq))
            i += 2
        elif tok.type in ("fence", "code_block", "hr"):
            if tok.map is not None:
                src = source(tok.map[0], tok.map[1])
            else:
                src = ""
            blocks.append(Block("text", 0, src, page_no, None))
            i += 1
        elif not tok.type.endswith("_open"):
            i += 1              # the end of a block already taken whole
        else:
            # bullet_list_open, ordered_list_open, blockquote_open, etc.
            if tok.map is not None:
                src = source(tok.map[0], tok.map[1])
            else:
                src = ""
            blocks.append(Block("text", 0, src, page_no, None))
            i += 1

    return blocks


def split_marked(text: str, first: int, last: int) -> list[Section] | None:
    """Split editor text at page markers into sections."""
    lines = text.splitlines()

    # Collect marker positions and their page ranges.
    markers: list[tuple[int, int, int]] = []  # (line_idx, first_page, last_page)
    for idx, line in enumerate(lines):
        stripped = line.strip()
        m = _PAGE_MARKER.match(stripped)
        if m:
            markers.append((idx, int(m.group(1)), int(m.group(1))))
            continue
        m = _PAGES_MARKER.match(stripped)
        if m:
            markers.append((idx, int(m.group(1)), int(m.group(2))))

    if not markers:
        return None

    # Validate page ranges and duplicates.
    seen: set[int] = set()
    for _, lo, hi in markers:
        if lo > hi:
            raise ValueError(f"The marker for pages {lo}-{hi} is backwards: the first page comes first.")
        for p in range(lo, hi + 1):
            if p < first or p > last:
                raise ValueError(f"There is a marker for page {p}, but only pages {first} to {last} can be edited here.")
            if p in seen:
                raise ValueError(f"Page {p} has more than one marker.")
            seen.add(p)

    # Build sections.
    sections: list[Section] = []
    for i, (line_idx, lo, hi) in enumerate(markers):
        end_idx = markers[i + 1][0] if i + 1 < len(markers) else len(lines)
        body = "\n".join(lines[line_idx + 1 : end_idx]).strip()

        if i == 0:
            front = "\n".join(lines[:line_idx]).strip()
            if front:
                if lo == first:
                    body = (front + "\n" + body).strip() if body else front
                else:
                    if first in seen:
                        raise ValueError(f"Page {first} has more than one marker.")
                    sections.append((first, first, front))
                    seen.add(first)

        sections.append((lo, hi, body))

    return sections


def join_marked(sections: list[Section]) -> str:
    """Join sections back into editor text with page markers."""
    parts: list[str] = []
    for lo, hi, body in sections:
        if lo == hi:
            marker = f"<!-- page {lo} -->"
        else:
            marker = f"<!-- pages {lo}-{hi} -->"
        parts.append(marker + "\n" + body)
    return "\n\n".join(parts) + "\n"
