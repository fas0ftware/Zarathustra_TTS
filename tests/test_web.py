"""Zarathustra Web: library, files, subtitles and the HTTP guards (no network: the engine is faked)."""
import http.client
import importlib.util
import json
import os
import socket
import sys
import tempfile
import threading
import types
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if importlib.util.find_spec("edge_tts") is None:  # the tests run without the real package too
    sys.modules["edge_tts"] = types.ModuleType("edge_tts")

import voice_engine  # noqa: E402
import web  # noqa: E402
from web_base import HttpError  # noqa: E402

SRT = "1\n00:00:00,100 --> 00:00:02,500\nHello there.\n\n2\n00:00:02,600 --> 00:00:04,000\nSecond line.\n"


async def fake_generate(self, text, output_file, subtitle_file=None):
    if not text.strip():
        raise ValueError("There is no text to convert.")
    Path(output_file).write_bytes(b"\xff\xfb" * 6000)
    if subtitle_file:
        Path(subtitle_file).write_text(SRT, encoding="utf-8")
    return voice_engine.Result(output_file, subtitle_file, 12000)


@pytest.fixture
def studio(tmp_path):
    with mock.patch.object(voice_engine.VoiceEngine, "generate_audio", fake_generate):
        yield web.Studio(tmp_path / "narrations")


def test_generate_list_files_and_delete(studio):
    item = studio.generate("Hello there. Second line.", "en-GB-RyanNeural", "+10%", "+0Hz", "+0%", True, "")
    assert item["title"] == "Hello there. Second line." and item["seconds"] == 2.0 and item["srt"]
    assert [i["id"] for i in studio.items()] == [item["id"]]
    data, ctype, headers = studio.file(item["id"], "mp3")
    assert ctype == "audio/mpeg" and data.startswith(b"\xff\xfb")
    assert 'filename="Hello-there-Second-line.mp3"' in headers["Content-Disposition"]
    assert [c["text"] for c in web.parse_srt(studio.file(item["id"], "srt")[0].decode())] == ["Hello there.", "Second line."]
    studio.delete(item["id"])
    assert studio.items() == [] and not list(studio.folder.glob("*.mp3"))


def test_turkish_title_downloads(studio):
    # HTTP headers are Latin-1: "ş" in the file name used to crash the response (empty reply)
    item = studio.generate("Merhaba.", "tr-TR-EmelNeural", "+0%", "+0Hz", "+0%", True, "Kuşların şarkısı İstanbul'da")
    header = studio.file(item["id"], "mp3")[2]["Content-Disposition"]
    header.encode("latin-1")
    assert 'filename="Kuslarin-sarkisi-Istanbul-da.mp3"' in header
    assert "filename*=UTF-8''Ku%C5%9Flar%C4%B1n" in header


def test_bad_settings_and_empty_text_are_400(studio):
    for kwargs in ({"voice": "en GB; rm"}, {"rate": "fast"}, {"pitch": "+2"}, {"volume": "loud"}):
        args = {"voice": "en-GB-RyanNeural", "rate": "+0%", "pitch": "+0Hz", "volume": "+0%"} | kwargs
        with pytest.raises(HttpError) as err:
            studio.generate("text", args["voice"], args["rate"], args["pitch"], args["volume"], False, "")
        assert err.value.status == 400
    with pytest.raises(HttpError):
        studio.generate("   ", "en-GB-RyanNeural", "+0%", "+0Hz", "+0%", False, "")


def test_one_generation_at_a_time(studio):
    studio.busy.acquire()
    try:
        with pytest.raises(HttpError) as err:
            studio.generate("text", "en-GB-RyanNeural", "+0%", "+0Hz", "+0%", False, "")
        assert err.value.status == 409
    finally:
        studio.busy.release()


def test_files_cannot_leave_the_folder(studio):
    (studio.folder.parent / "secret.mp3").write_bytes(b"x")
    for item_id, kind in (("../secret", "mp3"), ("0123456789ab", "mp3"), ("0123456789ab", "txt")):
        with pytest.raises(HttpError):
            studio.file(item_id, kind)


def test_parse_srt_skips_broken_blocks():
    cues = web.parse_srt(SRT + "\n3\nnot a time\nx\n\n4\n00:00:05,000 --> nonsense\ny\n")
    assert [(c["start"], c["end"]) for c in cues] == [(0.1, 2.5), (2.6, 4.0)]


class TestHttp:
    @classmethod
    def setup_class(cls):
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        cls.port = sock.getsockname()[1]
        sock.close()
        cls.patch = mock.patch.object(voice_engine.VoiceEngine, "generate_audio", fake_generate)
        cls.patch.start()
        app = web.build_app(web.Studio(Path(tempfile.mkdtemp())))
        cls.server = ThreadingHTTPServer(("127.0.0.1", cls.port), app.handler(cls.port))
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def teardown_class(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.patch.stop()

    def call(self, method, path, body=None, **headers):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        h = {"Host": f"127.0.0.1:{self.port}"}
        if body is not None:
            h |= {"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{self.port}"}
        h |= headers
        conn.request(method, path, json.dumps(body) if body is not None else None, h)
        r = conn.getresponse()
        return r.status, r.read()

    def test_generate_and_fetch_over_http(self):
        status, data = self.call("POST", "/api/generate", {"text": "Hello there.", "voice": "en-GB-RyanNeural"})
        assert status == 200, data
        item_id = json.loads(data)["id"]
        assert self.call("GET", f"/api/files/{item_id}.mp3")[0] == 200
        assert json.loads(self.call("GET", f"/api/cues/{item_id}")[1])[0]["text"] == "Hello there."
        assert self.call("POST", "/api/library/delete", {"id": item_id})[0] == 200
        status, data = self.call("POST", "/api/generate", {"text": "Merhaba.", "voice": "tr-TR-EmelNeural", "title": "Şiir ğüçö"})
        item_id = json.loads(data)["id"]
        assert self.call("GET", f"/api/files/{item_id}.mp3")[0] == 200
        assert self.call("GET", f"/api/files/{item_id}.srt")[0] == 200

    def test_guards(self):
        assert self.call("GET", "/api/library", Host="evil.example")[0] == 403
        assert self.call("POST", "/api/generate", {"text": "x", "voice": "en-GB-RyanNeural"}, Origin="http://evil.example")[0] == 403
        assert self.call("POST", "/api/generate", {"text": "x" * 20001, "voice": "en-GB-RyanNeural"})[0] == 400
        assert self.call("POST", "/api/generate", {"text": "x", "voice": "en-GB-RyanNeural", "srt": "yes"})[0] == 400
        assert self.call("GET", "/api/files/..%2Fweb.mp3")[0] == 404
        assert self.call("GET", "/static/../web.py")[0] == 404
