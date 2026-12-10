"""Search by meaning: embedding chunks, merging the two result lists, and falling back to words."""
import json

import httpx
import pytest

import pdfs
from ai_print_knowledge_server import cli, db, embed, embeddings, index, inbox, worker
from ai_print_knowledge_server.chunk import Chunk
from ai_print_knowledge_server.config import Settings

A = "20261201T090000Z-0000000a"     # sam's garden plan
B = "20261203T090000Z-0000000b"     # Alex's boiler manual
C = "20261205T090000Z-0000000c"     # sam's trip notes
D = "20261206T090000Z-0000000d"     # a reprint of the boiler manual

GARDEN, HEATING, TRAVEL, OTHER = [1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]
MEANING = {                         # what each text is about, as the fake model sees it
    "Plant tomatoes": GARDEN,
    "Water the tomatoes": [0.9, 0.1, 0, 0],
    "Bleed the radiators": HEATING,
    "E119": [0, 0.9, 0, 0.1],
    "ferry": [0.2, 0, 1, 0],
    "why is my house cold": HEATING,
    "tomatoes frost": GARDEN,
    "tomatoes sandwich": [0, 1, 0.3, 0],    # a question whose words and meaning point at different documents
}


class Embedder:
    """An embeddings endpoint that knows a few texts by heart."""

    def __init__(self, s, meaning=MEANING, *, down=False, size=None, refuse=()):
        self.requests, self.meaning, self.down, self.size, self.refuse = [], meaning, down, size, refuse
        self.client = embed.EmbedClient(s, transport=httpx.MockTransport(self._answer))

    def _answer(self, request):
        self.requests.append(request)
        if self.down:
            raise httpx.ConnectError("connection refused", request=request)
        if request.method == "GET":
            return httpx.Response(200, json={"data": []})
        texts = [t.split(": ", 1)[1] for t in json.loads(request.content)["input"]]
        if any(word in text for text in texts for word in self.refuse):
            return httpx.Response(400, json={"error": "input too long"})
        return httpx.Response(200, json={"data": [{"index": i, "embedding": self._vector(t)} for i, t in enumerate(texts)]})

    def _vector(self, text):
        vector = next((v for key, v in self.meaning.items() if key in text), OTHER)
        return [float(x) for x in vector][: self.size] if self.size else [float(x) for x in vector]

    def sent(self):
        return [t for r in self.requests if r.method == "POST" for t in json.loads(r.content)["input"]]


def add_job(conn, job_id, *, user="sam", title="Untitled", duplicate_of=None):
    received = f"{job_id[0:4]}-{job_id[4:6]}-{job_id[6:8]}T09:00:00Z"
    conn.execute(
        "INSERT INTO jobs(id, job_name, title, user_name, received_at, status, duplicate_of) VALUES (?,?,?,?,?,?,?)",
        (job_id, "doc", title, user, received, "ready", duplicate_of))
    conn.commit()


def text(seq, content, page=1, heading="Notes"):
    return Chunk(seq, "text", page, page, heading, content)


@pytest.fixture
def s4(tmp_path):
    return Settings(data_dir=tmp_path / "data", db_path=tmp_path / "db" / "index.sqlite", embed_dim=4,
                    embed_model="test-embed", portal_base_url="http://printhost.local:8630")


@pytest.fixture
def lib(s4):
    """Three documents, nothing embedded yet."""
    conn = db.connect(s4.db_path)
    db.migrate(conn, embed_dim=4)
    add_job(conn, A, user="sam", title="Garden plan")
    add_job(conn, B, user="Alex", title="Boiler manual")
    add_job(conn, C, user="sam", title="Trip notes")
    index.write_chunks(conn, A, [text(0, "Plant tomatoes after the last frost.", page=1),
                                 text(1, "Water the tomatoes twice a week.", page=2)])
    index.write_chunks(conn, B, [
        text(0, "Bleed the radiators before winter. Pressure should read 1.5 bar.", page=4, heading="Boiler manual > Maintenance"),
        Chunk(1, "table", 5, 5, "Boiler manual > Faults", "| Code | Meaning |\n|---|---|\n| E119 | Low pressure |",
              asset_kind="table", asset_seq=1)])
    index.write_chunks(conn, C, [text(0, "The ferry leaves at nine; pack the tomatoes sandwich.")])
    yield conn
    conn.close()


@pytest.fixture
def embedded(lib, s4):
    assert embeddings.run_once(lib, s4, Embedder(s4).client) == 5
    return lib


def found(result):
    return [(h.job_id, h.page) for h in result.hits]


# --- embedding what was printed -------------------------------------------------

def test_pending_chunks_are_embedded(lib, s4):
    model = Embedder(s4)
    assert embeddings.pending(lib) == 5
    assert embeddings.run_once(lib, s4, model.client, batch=2) == 2
    assert len(model.requests) == 1 and embeddings.pending(lib) == 3
    assert embeddings.run_once(lib, s4, model.client, batch=32) == 3
    assert embeddings.run_once(lib, s4, model.client) == 0 and len(model.requests) == 2
    assert lib.execute("SELECT count(*) FROM chunks_vec").fetchone()[0] == 5
    assert {r[0] for r in lib.execute("SELECT embed_status FROM chunks")} == {"done"}
    assert {r[0] for r in lib.execute("SELECT embed_status FROM jobs")} == {"done"}
    meta = {r["key"]: r["value"] for r in lib.execute("SELECT key, value FROM meta")}
    assert (meta["embeddings_ok"], meta["embed_model"], meta["embed_dim"]) == ("1", "test-embed", "4")
    # The section a chunk sits in is part of what is embedded.
    assert "search_document: Boiler manual > Maintenance\nBleed the radiators before winter." in model.sent()[2][:90]


def test_a_job_waits_until_all_its_chunks_are_embedded(lib, s4):
    embeddings.run_once(lib, s4, Embedder(s4).client, batch=1)
    assert lib.execute("SELECT embed_status FROM jobs WHERE id = ?", (A,)).fetchone()[0] == "pending"


def test_endpoint_down_leaves_everything_waiting(lib, s4):
    assert embeddings.run_once(lib, s4, Embedder(s4, down=True).client) == 0
    assert embeddings.pending(lib) == 5 and lib.execute("SELECT count(*) FROM chunks_vec").fetchone()[0] == 0
    assert lib.execute("SELECT value FROM meta WHERE key = 'embeddings_ok'").fetchone()[0] == "0"
    assert embeddings.run_once(lib, s4, Embedder(s4).client) == 5
    assert lib.execute("SELECT value FROM meta WHERE key = 'embeddings_ok'").fetchone()[0] == "1"


def test_blocked_endpoint_leaves_everything_waiting(lib, s4):
    s4.embed_base_url = "http://8.8.8.8/v1"
    model = Embedder(s4)
    assert embeddings.run_once(lib, s4, model.client) == 0 and model.requests == []
    assert embeddings.pending(lib) == 5


def test_dimension_mismatch_is_refused(lib, s4):
    with pytest.raises(embeddings.DimensionMismatch, match="reembed"):
        embeddings.run_once(lib, s4, Embedder(s4, size=3).client)
    assert lib.execute("SELECT count(*) FROM chunks_vec").fetchone()[0] == 0
    assert embeddings.pending(lib) == 5
    assert lib.execute("SELECT value FROM meta WHERE key = 'embeddings_ok'").fetchone()[0] == "0"


def test_a_changed_model_is_refused_until_reembed(embedded, s4):
    index.write_chunks(embedded, C, [text(0, "The ferry leaves at ten now.")])
    s4.embed_model = "another-model"
    model = Embedder(s4)
    with pytest.raises(embeddings.DimensionMismatch, match="reembed"):
        embeddings.run_once(embedded, s4, model.client)
    assert model.requests == [] and embeddings.pending(embedded) == 1


def test_one_refused_text_does_not_hold_up_the_rest(lib, s4):
    model = Embedder(s4, refuse=("ferry",))
    assert embeddings.run_once(lib, s4, model.client) == 4
    states = {r["content"][:9]: r["embed_status"] for r in lib.execute("SELECT content, embed_status FROM chunks")}
    assert states["The ferry"] == "failed" and set(states.values()) == {"done", "failed"}
    assert embeddings.pending(lib) == 0 and embeddings.run_once(lib, s4, model.client) == 0
    assert lib.execute("SELECT embed_status FROM jobs WHERE id = ?", (C,)).fetchone()[0] == "failed"


def test_a_model_that_refuses_every_text_is_not_working(lib, s4):
    # LM Studio answers 400 to everything while no model, or the wrong one, is loaded.
    # That must not write off the whole library as "cannot be embedded".
    everything = Embedder(s4, refuse=("",))
    assert embeddings.run_once(lib, s4, everything.client) == 0
    assert embeddings.pending(lib) == 5
    assert lib.execute("SELECT count(*) FROM chunks WHERE embed_status = 'failed'").fetchone()[0] == 0
    assert lib.execute("SELECT value FROM meta WHERE key = 'embeddings_ok'").fetchone()[0] == "0"
    assert embeddings.run_once(lib, s4, Embedder(s4).client) == 5
    assert lib.execute("SELECT value FROM meta WHERE key = 'embeddings_ok'").fetchone()[0] == "1"


def test_the_last_waiting_text_is_kept_when_the_model_refuses_everything(lib, s4):
    assert embeddings.run_once(lib, s4, Embedder(s4).client, batch=4) == 4
    assert embeddings.run_once(lib, s4, Embedder(s4, refuse=("",)).client) == 0
    assert embeddings.pending(lib) == 1


def test_a_text_refused_on_its_own_is_given_up_on_when_the_model_takes_others(lib, s4):
    model = Embedder(s4, refuse=("ferry",))
    for _ in range(5):
        embeddings.run_once(lib, s4, model.client, batch=1)
    states = [r[0] for r in lib.execute("SELECT embed_status FROM chunks ORDER BY embed_status")]
    assert states == ["done"] * 4 + ["failed"]


def test_changed_text_is_embedded_again(embedded, s4):
    embedded.execute("UPDATE chunks SET content = 'Bleed the radiators every autumn.', embed_status = 'pending'"
                     " WHERE job_id = ? AND seq = 0", (B,))
    embedded.commit()
    assert embeddings.run_once(embedded, s4, Embedder(s4).client) == 1
    assert embedded.execute("SELECT count(*) FROM chunks_vec").fetchone()[0] == 5


def test_new_chunks_put_the_job_back_in_line(embedded, s4):
    index.write_chunks(embedded, C, [text(0, "The ferry leaves at ten now.")])
    assert embedded.execute("SELECT embed_status FROM jobs WHERE id = ?", (C,)).fetchone()[0] == "pending"
    assert embedded.execute("SELECT count(*) FROM chunks_vec").fetchone()[0] == 4, "the old chunk's vector went with it"


def test_reembed_resets(embedded, s4, monkeypatch):
    monkeypatch.setenv("APKS_DATA", str(s4.data_dir))
    monkeypatch.setenv("APKS_DB", str(s4.db_path))
    monkeypatch.setenv("EMBED_MODEL", "smaller-model")
    monkeypatch.setenv("EMBED_DIM", "3")
    embedded.commit()
    assert cli.main(["reembed"]) == 0
    assert embedded.execute("SELECT count(*) FROM chunks_vec").fetchone()[0] == 0
    assert embeddings.pending(embedded) == 5
    assert {r[0] for r in embedded.execute("SELECT embed_status FROM jobs")} == {"pending"}
    meta = {r["key"]: r["value"] for r in embedded.execute("SELECT key, value FROM meta")}
    assert (meta["embed_model"], meta["embed_dim"]) == ("smaller-model", "3")

    s3 = Settings(data_dir=s4.data_dir, db_path=s4.db_path, embed_dim=3, embed_model="smaller-model")
    assert embeddings.run_once(embedded, s3, Embedder(s3, size=3).client) == 5
    result = index.search_text(embedded, s3, Embedder(s3, size=3).client, "why is my house cold")
    assert result.mode == "hybrid" and found(result)[0] == (B, 4)


# --- searching -------------------------------------------------------------------

def test_semantic_only_match_found(embedded, s4):
    query = "why is my house cold"
    assert index.search(embedded, s4, query).hits == [], "no word of the question is in any document"
    result = index.search_text(embedded, s4, Embedder(s4).client, query)
    assert result.mode == "hybrid" and found(result)[:2] == [(B, 4), (B, 5)]
    top = result.hits[0]
    assert top.title == "Boiler manual" and top.heading == "Boiler manual > Maintenance" and top.kind == "text"
    assert top.snippet.startswith("Bleed the radiators before winter.") and top.user == "Alex"


def test_fusion_prefers_double_hits(embedded, s4):
    result = index.search_text(embedded, s4, Embedder(s4).client, "tomatoes frost")
    assert found(result)[0] == (A, 1), "first by words and first by meaning"
    assert result.hits[0].score == pytest.approx(2 / 61) and result.hits[0].score > result.hits[1].score
    assert "frost" in result.hits[0].snippet


def test_a_chunk_in_both_lists_beats_the_top_of_one(embedded, s4):
    # By words the trip notes come first; by meaning the boiler manual does. The trip
    # notes are in both lists, the boiler manual only in one.
    result = index.search_text(embedded, s4, Embedder(s4).client, "tomatoes sandwich")
    assert found(result)[0] == (C, 1) and (B, 4) in found(result)
    assert len(result.hits) == 5 and len(set(h.chunk_id for h in result.hits)) == 5
    scores = [h.score for h in result.hits]
    assert scores == sorted(scores, reverse=True)


def test_limit_applies_after_merging(embedded, s4):
    result = index.search_text(embedded, s4, Embedder(s4).client, "tomatoes sandwich", limit=2)
    assert len(result.hits) == 2 and found(result)[0] == (C, 1)


def test_endpoint_down_falls_back(embedded, s4):
    result = index.search_text(embedded, s4, Embedder(s4, down=True).client, "tomatoes")
    assert result.mode == "keyword" and {h.job_id for h in result.hits} == {A, C}
    blocked = Settings(data_dir=s4.data_dir, db_path=s4.db_path, embed_dim=4, embed_model="test-embed",
                       embed_base_url="http://8.8.8.8/v1")
    result = index.search_text(embedded, blocked, Embedder(blocked).client, "tomatoes")
    assert result.mode == "keyword" and len(result.hits) == 3


def test_without_a_client_search_matches_words(embedded, s4):
    result = index.search_text(embedded, s4, None, "tomatoes")
    assert result.mode == "keyword" and len(result.hits) == 3


def test_nothing_embedded_yet_asks_the_model_nothing(lib, s4):
    model = Embedder(s4)
    result = index.search_text(lib, s4, model.client, "tomatoes")
    assert result.mode == "keyword" and len(result.hits) == 3 and model.requests == []


def test_a_query_vector_of_the_wrong_size_falls_back(embedded, s4):
    result = index.search_text(embedded, s4, Embedder(s4, size=3).client, "tomatoes")
    assert result.mode == "keyword" and len(result.hits) == 3


def test_vectors_from_another_model_are_not_compared(embedded, s4):
    s4.embed_model = "another-model"
    model = Embedder(s4)
    result = index.search_text(embedded, s4, model.client, "why is my house cold")
    assert result.mode == "keyword" and result.hits == [] and model.requests == []


def test_filters_apply_to_vector_side(embedded, s4):
    client = Embedder(s4).client
    query = "why is my house cold"       # by meaning, Alex's boiler manual
    mine = index.search_text(embedded, s4, client, query, user="sam")
    assert mine.hits and {h.user for h in mine.hits} == {"sam"} and B not in {h.job_id for h in mine.hits}
    assert found(index.search_text(embedded, s4, client, query, kinds=["table"])) == [(B, 5)]
    assert {h.job_id for h in index.search_text(embedded, s4, client, query, job_ids=[A]).hits} == {A}
    assert index.search_text(embedded, s4, client, query, job_ids=[]).hits == []
    assert found(index.search_text(embedded, s4, client, query, date_from="2026-12-04")) == [(C, 1)]
    assert index.search_text(embedded, s4, client, query, date_to="2026-11-30").hits == []


def test_reprints_are_hidden_on_the_vector_side_too(embedded, s4):
    add_job(embedded, D, user="Alex", title="Boiler manual", duplicate_of=B)
    index.write_chunks(embedded, D, [text(0, "Bleed the radiators before winter. Pressure should read 1.5 bar.", page=4)])
    client = Embedder(s4).client
    embeddings.run_once(embedded, s4, client)
    query = "why is my house cold"
    assert D not in {h.job_id for h in index.search_text(embedded, s4, client, query).hits}
    assert D in {h.job_id for h in index.search_text(embedded, s4, client, query, include_duplicates=True).hits}


def test_punctuation_only_query_finds_nothing(embedded, s4):
    model = Embedder(s4)
    assert index.search_text(embedded, s4, model.client, "  ?! ").hits == [] and model.requests == []


# --- the portal and the worker -----------------------------------------------------

def test_api_search_is_hybrid_when_it_can_be(embedded, s4):
    from fastapi.testclient import TestClient

    from ai_print_knowledge_server.api.app import create_app

    embedded.commit()
    with_model = TestClient(create_app(s4, embed_client=Embedder(s4).client))
    body = with_model.get("/api/v1/search", params={"q": "why is my house cold"}).json()
    assert body["mode"] == "hybrid" and body["results"][0]["job_id"] == B
    page = with_model.get("/search", params={"q": "why is my house cold"}).text
    assert "Boiler manual" in page and "matching words only" not in page

    offline = TestClient(create_app(s4))
    body = offline.get("/api/v1/search", params={"q": "tomatoes"}).json()
    assert body["mode"] == "keyword" and len(body["results"]) == 3
    assert "matching words only" in offline.get("/search", params={"q": "tomatoes"}).text


def test_worker_embeds_what_it_processed(s4, tmp_path):
    job_id = inbox.submit(s4, pdfs.headings(tmp_path / "headings.pdf"), job_name="Headings")
    model = Embedder(s4)
    worker.run(s4, once=True, embedder=model.client)
    conn = db.connect(s4.db_path)
    try:
        job = conn.execute("SELECT status, embed_status FROM jobs WHERE id = ?", (job_id,)).fetchone()
        assert (job["status"], job["embed_status"]) == ("ready", "done")
        chunks = conn.execute("SELECT count(*) FROM chunks").fetchone()[0]
        assert chunks > 0 and conn.execute("SELECT count(*) FROM chunks_vec").fetchone()[0] == chunks
    finally:
        conn.close()


def test_worker_carries_on_without_the_embedding_model(s4, tmp_path):
    job_id = inbox.submit(s4, pdfs.headings(tmp_path / "headings.pdf"), job_name="Headings")
    model = Embedder(s4, down=True)
    worker.run(s4, once=True, embedder=model.client)
    conn = db.connect(s4.db_path)
    try:
        job = conn.execute("SELECT status, embed_status FROM jobs WHERE id = ?", (job_id,)).fetchone()
        assert (job["status"], job["embed_status"]) == ("ready", "pending")
    finally:
        conn.close()
    assert len(model.requests) == 1, "one try, then left for the next run"


def test_a_chunk_changed_while_it_was_embedded_waits_for_its_new_words(lib, s4):
    """An owner's edit can land while the worker is asking the model: the vector
    made from the old words must not be kept for the new ones."""
    from ai_print_knowledge_server import db as _db

    model = Embedder(s4)
    answer = model._answer

    def edit_meanwhile(request):
        other = _db.connect(s4.db_path)
        other.execute("UPDATE chunks SET content = 'Water the tomatoes daily.' WHERE content LIKE 'Water%'")
        other.commit()
        other.close()
        return answer(request)

    model.client = embed.EmbedClient(s4, transport=httpx.MockTransport(edit_meanwhile))
    embeddings.run_once(lib, s4, model.client)
    row = lib.execute("SELECT id, embed_status FROM chunks WHERE content LIKE 'Water%'").fetchone()
    assert row["embed_status"] == "pending"
    assert lib.execute("SELECT count(*) FROM chunks_vec WHERE chunk_id = ?", (row["id"],)).fetchone()[0] == 0
