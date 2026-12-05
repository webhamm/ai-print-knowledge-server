"""Pictures in document.md.

The parser leaves `<!-- figure N -->` where picture N sits in reading order.
`link_assets` turns each into `![…](asset://<asset id>)`; `apply_caption`
later fills in what the vision model said about it.
"""
from __future__ import annotations

import re

from . import layout
from .parse import Figure

_PLACEHOLDER_RE = re.compile(r"<!-- figure (\d+) -->")
_ALT_MAX = 160


def link_assets(markdown: str, figures: list[Figure], job_id: str) -> str:
    """Placeholder N becomes a link to figure N of this job. A placeholder with
    no figure behind it is removed along with its blank line."""
    by_seq = {f.seq: f for f in figures}

    def link(match: re.Match) -> str:
        figure = by_seq.get(int(match.group(1)))
        if figure is None:
            return "\x00"
        return f"![{_alt(figure.text)}](asset://{layout.asset_id(job_id, 'figure', figure.seq)})"

    text = _PLACEHOLDER_RE.sub(link, markdown)
    return re.sub(r"\x00\n\n?", "", text).replace("\x00", "")


def apply_caption(markdown: str, asset_id: str, caption: str, description: str) -> str:
    """Set the picture's alt text to `caption` and put `description` in a quoted
    block on the lines right under it, replacing an earlier one. Calling it
    again with the same words changes nothing."""
    image = re.compile(r"^!\[[^\]\n]*\]\(asset://" + re.escape(asset_id) + r"\)[ \t]*$", re.MULTILINE)
    match = image.search(markdown)
    if match is None:
        return markdown
    rest = markdown[match.end():]
    # Our block starts on the very next line; a quote from the document itself
    # is always separated from the picture by a blank line.
    earlier = re.match(r"(?:\n>[^\n]*)+", rest)
    if earlier:
        rest = rest[earlier.end():]
    lines = [_line(line) for line in description.splitlines()]
    quoted = "".join(f"\n> {line}" for line in lines if line)
    return f"{markdown[:match.start()]}![{_alt(caption)}](asset://{asset_id}){quoted}{rest}"


def _line(text: str) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    return _plain(re.sub(r"^(?:>\s*)+", "", text))


def _alt(text: str) -> str:
    return _plain(re.sub(r"\s+", " ", text or "").strip())[:_ALT_MAX].strip()


def _plain(text: str) -> str:
    """Square brackets would end the alt text or start a link of their own."""
    return text.replace("[", "(").replace("]", ")")
