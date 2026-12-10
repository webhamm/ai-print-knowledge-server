"""The vision model client: what it sends, what it accepts, how it fails."""
import base64
import io
import json

import httpx
import pytest
from PIL import Image

from ai_print_knowledge_server import vlm
from ai_print_knowledge_server.config import RemoteInferenceBlocked, Settings

GOOD = {"caption": "Bar chart of rainfall by month", "description": "Four blue bars. March is the tallest.",
        "visible_text": "Rainfall by month Jan Feb Mar Apr", "kind": "chart"}


def reply(content, status=200):
    return httpx.Response(status, json={"choices": [{"message": {"role": "assistant", "content": content}}]})


def client_with(handler, **settings):
    seen = []

    def record(request):
        seen.append(request)
        return handler(request)

    s = Settings(vlm_base_url="http://192.168.1.71:11434/v1", vlm_model="test-vision", **settings)
    return vlm.VisionClient(s, transport=httpx.MockTransport(record)), seen


@pytest.fixture
def picture(tmp_path):
    path = tmp_path / "chart.png"
    Image.new("RGB", (640, 400), (40, 90, 200)).save(path)
    return path


def sent_image(request) -> Image.Image:
    body = json.loads(request.content)
    (part,) = [p for p in body["messages"][-1]["content"] if p["type"] == "image_url"]
    url = part["image_url"]["url"]
    assert url.startswith("data:image/jpeg;base64,")
    return Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1])))


def test_caption_request_and_reply(picture):
    client, seen = client_with(lambda r: reply(json.dumps(GOOD)))
    caption = client.caption(picture, context="From 'Weather report', page 2.")
    assert caption == vlm.Caption(GOOD["caption"], GOOD["description"], GOOD["visible_text"], "chart")
    (request,) = seen
    assert request.method == "POST" and str(request.url) == "http://192.168.1.71:11434/v1/chat/completions"
    assert "authorization" not in request.headers
    body = json.loads(request.content)
    assert body["model"] == "test-vision" and body["messages"][0]["role"] == "system"
    assert "JSON" in body["messages"][0]["content"] and "handwriting" in body["messages"][0]["content"]
    text = " ".join(p["text"] for p in body["messages"][-1]["content"] if p["type"] == "text")
    assert "From 'Weather report', page 2." in text
    image = sent_image(request)
    assert image.format == "JPEG" and image.size == (640, 400)


def test_api_key_is_sent_as_bearer(picture):
    client, seen = client_with(lambda r: reply(json.dumps(GOOD)), vlm_api_key="sk-local")
    client.caption(picture, context="")
    assert seen[0].headers["authorization"] == "Bearer sk-local"


def test_timeout_is_120_seconds():
    client, _ = client_with(lambda r: reply("{}"))
    assert client.timeout.read == 120 and client.timeout.connect <= 10


@pytest.mark.parametrize("content", [
    "```json\n" + json.dumps(GOOD) + "\n```",
    "<think>The user wants JSON. It has bars.</think>\n" + json.dumps(GOOD),
    "Here is the description:\n" + json.dumps(GOOD) + "\nI hope this helps.",
    [{"type": "text", "text": json.dumps(GOOD)}],
])
def test_json_is_found_inside_wrappers(picture, content):
    client, seen = client_with(lambda r: reply(content))
    assert client.caption(picture, context="").caption == GOOD["caption"]
    assert len(seen) == 1


def test_bad_json_retries_then_keeps_text(picture):
    answers = iter(["It looks like a bar chart about rain.", "A bar chart about rain, four bars."])
    client, seen = client_with(lambda r: reply(next(answers)))
    caption = client.caption(picture, context="")
    assert len(seen) == 2
    second = json.loads(seen[1].content)["messages"]
    assert second[-2] == {"role": "assistant", "content": "It looks like a bar chart about rain."}
    assert second[-1]["role"] == "user" and "JSON" in second[-1]["content"]
    assert caption == vlm.Caption("", "A bar chart about rain, four bars.", "", "other")


def test_bad_json_then_good_json(picture):
    answers = iter(["A chart.", json.dumps(GOOD)])
    client, seen = client_with(lambda r: reply(next(answers)))
    assert client.caption(picture, context="").kind == "chart" and len(seen) == 2


def test_odd_fields_are_tidied(picture):
    odd = {"caption": "  A chart\nof rain  ", "description": ["not", "a", "string"], "visible_text": None,
           "kind": "infographic", "extra": 1}
    client, _ = client_with(lambda r: reply(json.dumps(odd)))
    assert client.caption(picture, context="") == vlm.Caption("A chart of rain", "", "", "other")


def test_json_with_nothing_in_it_counts_as_no_answer(picture):
    client, seen = client_with(lambda r: reply(json.dumps({"caption": "", "description": ""})))
    with pytest.raises(vlm.VisionUnavailable):
        client.caption(picture, context="")
    assert len(seen) == 2, "asked once more before giving up"


def test_image_resized_before_send(tmp_path):
    big = tmp_path / "big.png"
    Image.new("RGB", (4000, 3000), "white").save(big)
    client, seen = client_with(lambda r: reply(json.dumps(GOOD)))
    client.caption(big, context="")
    assert sent_image(seen[0]).size == (1568, 1176)


def test_see_through_picture_is_sent_on_white(tmp_path):
    path = tmp_path / "logo.png"
    Image.new("RGBA", (200, 100), (0, 0, 0, 0)).save(path)
    client, seen = client_with(lambda r: reply(json.dumps(GOOD)))
    client.caption(path, context="")
    image = sent_image(seen[0])
    assert image.mode == "RGB" and image.getpixel((100, 50))[0] > 240


def test_public_endpoint_blocked(picture):
    seen = []
    s = Settings(vlm_base_url="http://8.8.8.8/v1")
    client = vlm.VisionClient(s, transport=httpx.MockTransport(lambda r: seen.append(r) or reply("{}")))
    with pytest.raises(RemoteInferenceBlocked):
        client.caption(picture, context="")
    with pytest.raises(RemoteInferenceBlocked):
        client.transcribe_page(picture)
    assert client.healthy() is False and seen == []


def test_public_endpoint_allowed_when_the_owner_says_so(picture):
    seen = []
    s = Settings(vlm_base_url="http://8.8.8.8/v1", allow_remote_inference=True)
    client = vlm.VisionClient(s, transport=httpx.MockTransport(lambda r: seen.append(r) or reply(json.dumps(GOOD))))
    assert client.caption(picture, context="").kind == "chart" and len(seen) == 1


def boom(exc):
    def handler(request):
        raise exc
    return handler


@pytest.mark.parametrize("handler", [
    boom(httpx.ConnectError("refused")), boom(httpx.ReadTimeout("slow")),
    lambda r: httpx.Response(500, text="model crashed"), lambda r: httpx.Response(404, json={"error": "no such model"}),
    lambda r: httpx.Response(200, text="not json at all"), lambda r: httpx.Response(200, json={"choices": []}),
    lambda r: reply(""), lambda r: reply("<think>hmm</think>"),
], ids=["refused", "timeout", "500", "404", "garbled", "no-choices", "empty", "only-thinking"])
def test_failures_are_vision_unavailable(picture, handler):
    client, _ = client_with(handler)
    with pytest.raises(vlm.VisionUnavailable):
        client.caption(picture, context="")
    with pytest.raises(vlm.VisionUnavailable):
        client.transcribe_page(picture)


def test_unreadable_picture_is_not_a_server_problem(tmp_path):
    bad = tmp_path / "broken.png"
    bad.write_bytes(b"not a picture")
    client, seen = client_with(lambda r: reply(json.dumps(GOOD)))
    with pytest.raises(vlm.PictureUnreadable):
        client.caption(bad, context="")
    assert seen == []


def test_transcribe_page(picture):
    client, seen = client_with(lambda r: reply("<think>handwriting</think>```markdown\n# Shopping\n\n- milk\n- eggs\n```"))
    assert client.transcribe_page(picture) == "# Shopping\n\n- milk\n- eggs"
    body = json.loads(seen[0].content)
    assert "transcribe" in body["messages"][0]["content"].lower()
    assert sent_image(seen[0]).size == (640, 400)


def test_healthy():
    up, seen = client_with(lambda r: httpx.Response(200, json={"data": [{"id": "test-vision"}]}))
    assert up.healthy() is True
    assert seen[0].method == "GET" and str(seen[0].url) == "http://192.168.1.71:11434/v1/models"
    down, _ = client_with(boom(httpx.ConnectError("refused")))
    assert down.healthy() is False
    erroring, _ = client_with(lambda r: httpx.Response(503))
    assert erroring.healthy() is False


def test_without_a_transport_tests_cannot_reach_a_server(picture):
    # conftest swaps the default transport; a client built the way the worker builds it stays offline.
    client = vlm.VisionClient(Settings(vlm_base_url="http://192.168.1.71:11434/v1"))
    with pytest.raises(vlm.VisionUnavailable):
        client.caption(picture, context="")
