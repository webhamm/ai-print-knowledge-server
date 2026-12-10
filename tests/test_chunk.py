"""Blocks → chunks sized for search."""
from ai_print_knowledge_server.chunk import HARD_CHARS, TABLE_CHARS, chunk_blocks
from ai_print_knowledge_server.parse import Block


def h(level, text, page=1):
    return Block("heading", level, text, page, None)


def t(text, page=1):
    return Block("text", 0, text, page, None)


def table(markdown, seq=1, page=1):
    return Block("table", 0, markdown, page, seq)


def test_chunks_follow_headings():
    blocks = [h(1, "Report"), t("Sales grew."), h(2, "Costs"), t("Costs were flat."),
              h(2, "Outlook"), t("Steady.")]
    chunks = chunk_blocks(blocks)
    assert len(chunks) >= 3
    assert [c.heading_path for c in chunks] == ["Report", "Report > Costs", "Report > Outlook"]
    assert [c.content for c in chunks] == ["Sales grew.", "Costs were flat.", "Steady."]
    assert [c.seq for c in chunks] == [0, 1, 2]
    assert all(c.kind == "text" and c.asset_kind is None for c in chunks)


def test_heading_levels_pop():
    blocks = [h(1, "A"), h(2, "B"), h(3, "C"), t("deep"), h(2, "D"), t("back up"), h(1, "E"), t("top")]
    assert [c.heading_path for c in chunk_blocks(blocks) if c.content in ("deep", "back up", "top")] == [
        "A > B > C", "A > D", "E"]


def test_heading_without_body_is_still_findable():
    chunks = chunk_blocks([h(1, "GARAGE SALE SATURDAY")])
    assert [c.content for c in chunks] == ["GARAGE SALE SATURDAY"]


def test_text_before_any_heading():
    (c,) = chunk_blocks([t("just a note")])
    assert c.heading_path == "" and c.content == "just a note"


def test_paragraphs_pack_to_the_target():
    para = "word " * 100            # 500 characters
    chunks = chunk_blocks([h(1, "Long")] + [t(para.strip()) for _ in range(8)])
    assert len(chunks) == 4         # two or three paragraphs each, near 1,400 characters
    assert all(len(c.content) <= 1600 for c in chunks)


def test_no_chunk_over_hard_limit():
    huge = "A sentence that keeps going on and on. " * 400       # 15,600 characters, one block
    wall = "x" * 9000                                            # no spaces at all
    chunks = chunk_blocks([t(huge), t(wall)])
    assert all(len(c.content) <= HARD_CHARS == 2000 for c in chunks if c.kind == "text")
    assert "".join(c.content for c in chunks).count("x") == 9000
    assert sum(c.content.count("A sentence") for c in chunks) == 400


def test_small_table_stays_whole():
    md = "| Item | Qty |\n|---|---|\n| Widget | 4 |"
    (c,) = chunk_blocks([h(1, "Orders"), table(md, seq=2)])
    assert (c.kind, c.asset_kind, c.asset_seq, c.content, c.heading_path) == ("table", "table", 2, md, "Orders")


def test_big_table_split_repeats_header():
    header = "| Item | Qty | Note |\n|---|---|---|"
    rows = [f"| part-{n:04d} | {n} | {'filler ' * 12}|" for n in range(200)]
    chunks = chunk_blocks([table(header + "\n" + "\n".join(rows))])
    assert len(chunks) > 1
    assert all(c.kind == "table" and c.content.startswith(header) for c in chunks)
    assert all(len(c.content) <= TABLE_CHARS == 6000 for c in chunks)
    body = [line for c in chunks for line in c.content.splitlines()[2:]]
    assert body == rows
    assert {c.asset_seq for c in chunks} == {1}


def test_chunk_pages():
    blocks = [h(1, "Doc", page=1), t("first", page=1), t("second", page=2), h(2, "Later", page=3), t("third", page=3)]
    first, second = chunk_blocks(blocks)
    assert (first.page_start, first.page_end) == (1, 2)
    assert (second.page_start, second.page_end) == (3, 3)


def test_figures_are_linked_to_the_text_around_them():
    blocks = [h(1, "Trip"), t("The map below shows the route."), Block("figure", 0, "", 1, 3),
              h(2, "Costs"), Block("figure", 0, "", 2, 4), t("See the chart above.", page=2)]
    first, second = chunk_blocks(blocks)
    assert first.linked == [("figure", 3)]
    assert second.linked == [("figure", 4)]


def test_no_blocks_no_chunks():
    assert chunk_blocks([]) == []
