"""Edited Markdown read back into blocks, and the page markers of the text editor."""
import pytest

from ai_print_knowledge_server.mdblocks import join_marked, markdown_to_blocks, split_marked

J = "20261206T053418Z-4f6d9af5"


def test_headings_text_tables_and_pictures():
    md = (f"# Offer\n\nDear Chris,\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n![Logo](asset://{J}-f0002)\n\n"
          "- one\n- two\n")
    blocks = markdown_to_blocks(md, 3, job_id=J, tables={1: "| a | b |\n|---|---|\n| 1 | 2 |"})
    assert [(b.kind, b.level, b.ref_seq, b.page_no) for b in blocks] == [
        ("heading", 1, None, 3), ("text", 0, None, 3), ("table", 0, 1, 3), ("figure", 0, 2, 3), ("text", 0, None, 3)]
    assert blocks[0].text == "Offer"
    assert blocks[1].text == "Dear Chris,"
    assert blocks[4].text == "- one\n- two"


def test_an_edited_table_loses_its_csv():
    blocks = markdown_to_blocks("| a |\n|---|\n| 9 |\n", 1, job_id=J, tables={1: "| a |\n|---|\n| 1 |"})
    assert blocks[0].kind == "table" and blocks[0].ref_seq is None
    assert blocks[0].text == "| a |\n|---|\n| 9 |"


def test_a_picture_of_another_print_stays_text():
    other = "20261205T221923Z-0b1c2d3e"
    blocks = markdown_to_blocks(f"![x](asset://{other}-f0001)\n", 1, job_id=J, tables={})
    assert [b.kind for b in blocks] == ["text"]


def test_a_picture_inside_a_sentence_stays_text():
    blocks = markdown_to_blocks(f"See ![x](asset://{J}-f0001) here.\n", 1, job_id=J, tables={})
    assert [b.kind for b in blocks] == ["text"]


def test_heading_levels_and_quotes_and_code():
    md = "## Part\n\n> quoted\n> more\n\n```\ncode\n```\n"
    blocks = markdown_to_blocks(md, 2, job_id=J, tables={})
    assert [(b.kind, b.level, b.text) for b in blocks] == [
        ("heading", 2, "Part"), ("text", 0, "> quoted\n> more"), ("text", 0, "```\ncode\n```")]


def test_empty_text_gives_no_blocks():
    assert markdown_to_blocks("\n\n", 1, job_id=J, tables={}) == []


def test_split_and_join_round_trip():
    text = "intro\n<!-- page 1 -->\none\n<!-- pages 2-3 -->\ntwo and three\n"
    sections = split_marked(text, 1, 3)
    assert sections == [(1, 1, "intro\none"), (2, 3, "two and three")]
    assert split_marked(join_marked(sections), 1, 3) == sections


def test_text_before_a_later_first_marker_becomes_the_first_page():
    assert split_marked("lead\n<!-- page 3 -->\nthree\n", 2, 4) == [(2, 2, "lead"), (3, 3, "three")]


def test_markers_only_count_on_their_own_line():
    assert split_marked("see <!-- page 2 --> inline", 1, 3) is None


def test_no_markers():
    assert split_marked("just text", 1, 4) is None


def test_an_empty_section_is_kept_as_empty_text():
    assert split_marked("<!-- page 1 -->\n<!-- page 2 -->\ntwo", 1, 2) == [(1, 1, ""), (2, 2, "two")]


@pytest.mark.parametrize("text", [
    "<!-- page 5 -->\nx",
    "<!-- page 1 -->\na\n<!-- page 1 -->\nb",
    "<!-- pages 1-2 -->\na\n<!-- page 2 -->\nb",
    "<!-- pages 3-2 -->\na",
    "<!-- page 0 -->\na",
])
def test_bad_markers_are_refused(text):
    with pytest.raises(ValueError):
        split_marked(text, 1, 4)


def test_join_writes_one_marker_per_section():
    assert join_marked([(1, 1, "one"), (2, 3, "two")]) == "<!-- page 1 -->\none\n\n<!-- pages 2-3 -->\ntwo\n"
