"""Pictures in document.md: placeholders become asset links, captions are filled in later."""
from pathlib import Path

from ai_print_knowledge_server import markdown
from ai_print_knowledge_server.parse import Figure

J = "20261205T153326Z-9f2c41aa"


def fig(seq, text=""):
    return Figure(seq, 1, (0.1, 0.1, 0.5, 0.5), Path(f"figures/f{seq:04d}.png"), 640, 400, text)


def test_placeholders_become_asset_links():
    text = "# Title\n\nBefore.\n\n<!-- figure 1 -->\n\nBetween.\n\n<!-- figure 2 -->\n\nAfter.\n"
    out = markdown.link_assets(text, [fig(1), fig(2, "Rainfall by month")], J)
    assert out == (f"# Title\n\nBefore.\n\n![](asset://{J}-f0001)\n\nBetween.\n\n"
                   f"![Rainfall by month](asset://{J}-f0002)\n\nAfter.\n")


def test_placeholder_without_a_figure_is_removed():
    out = markdown.link_assets("One.\n\n<!-- figure 7 -->\n\nTwo.\n", [fig(1)], J)
    assert out == "One.\n\nTwo.\n"


def test_text_found_in_a_picture_cannot_break_the_link():
    out = markdown.link_assets("<!-- figure 1 -->\n", [fig(1, "Sales [2026]\n(draft) ![x](y)")], J)
    assert out == f"![Sales (2026) (draft) !(x)(y)](asset://{J}-f0001)\n"


def test_apply_caption_fills_alt_and_adds_description():
    text = f"Intro.\n\n![](asset://{J}-f0001)\n\nNext paragraph.\n"
    out = markdown.apply_caption(text, f"{J}-f0001", "Bar chart of rainfall", "Four blue bars.\nMarch is tallest.")
    assert out == (f"Intro.\n\n![Bar chart of rainfall](asset://{J}-f0001)\n"
                   "> Four blue bars.\n> March is tallest.\n\nNext paragraph.\n")


def test_apply_caption_idempotent():
    text = f"Intro.\n\n![Rainfall by month](asset://{J}-f0001)\n\n> A quote from the document itself.\n\nEnd.\n"
    once = markdown.apply_caption(text, f"{J}-f0001", "Bar chart", "Four bars.")
    assert markdown.apply_caption(once, f"{J}-f0001", "Bar chart", "Four bars.") == once
    assert "> A quote from the document itself." in once
    assert once.count("Four bars.") == 1


def test_apply_caption_replaces_an_earlier_caption():
    text = f"![](asset://{J}-f0001)\n\n![](asset://{J}-f0002)\n"
    first = markdown.apply_caption(text, f"{J}-f0001", "Old", "Old words.\nMore old words.")
    second = markdown.apply_caption(first, f"{J}-f0001", "New", "New words.")
    assert second == f"![New](asset://{J}-f0001)\n> New words.\n\n![](asset://{J}-f0002)\n"


def test_apply_caption_without_description_leaves_no_block():
    text = f"![](asset://{J}-f0001)\n\nEnd.\n"
    described = markdown.apply_caption(text, f"{J}-f0001", "Logo", "A red circle.")
    assert markdown.apply_caption(described, f"{J}-f0001", "Logo", "") == f"![Logo](asset://{J}-f0001)\n\nEnd.\n"


def test_apply_caption_makes_awkward_text_safe():
    text = f"![](asset://{J}-f0001)\n"
    out = markdown.apply_caption(text, f"{J}-f0001", "Chart [draft]\nv2", "Line one.\n\n> nested\n![x](http://e/x.png)")
    assert out.splitlines()[0] == f"![Chart (draft) v2](asset://{J}-f0001)"
    assert out.splitlines()[1:] == ["> Line one.", "> nested", "> !(x)(http://e/x.png)"]


def test_apply_caption_for_an_unknown_asset_changes_nothing():
    text = f"![](asset://{J}-f0001)\n"
    assert markdown.apply_caption(text, f"{J}-f0009", "x", "y") == text
