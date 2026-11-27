#!/usr/bin/env python3
"""Zarathustra Web: narrate a script in the browser.

    python web.py                  # http://127.0.0.1:8742, narrations are saved in ./narrations

Paste or type a script, pick a voice (filter by language), set rate, pitch and
volume, and generate. Every narration is kept in a small library with its
subtitles: play it, follow the current subtitle line, download the mp3 and .srt.
Local only: see web_base.py for the safety rules.
"""
import argparse
import asyncio
import json
import re
import sys
import threading
import time
import unicodedata
import uuid
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

import voice_engine
from web_base import App, HttpError, field

HERE = Path(__file__).resolve().parent
MAX_TEXT = 20000
BYTES_PER_SECOND = 6000  # Edge-TTS mp3: 48 kbit/s
ID_RE = re.compile(r"[0-9a-f]{12}")


class Studio:
    def __init__(self, folder: Path):
        self.folder = folder
        self.folder.mkdir(parents=True, exist_ok=True)
        self.index = folder / "library.json"
        self.lock = threading.Lock()
        self.busy = threading.Lock()
        self._voices = None

    def voices(self):
        if self._voices is None:
            try:
                raw = asyncio.run(voice_engine.list_voices(""))
            except Exception as exc:  # network: the page shows the message
                raise HttpError(502, f"could not load the voice list ({type(exc).__name__}); is the internet reachable?")
            self._voices = [{"name": v.get("ShortName", ""), "locale": v.get("Locale", ""),
                             "language": v.get("LocaleName") or v.get("Locale", ""), "gender": v.get("Gender", ""),
                             "traits": ", ".join((v.get("VoiceTag") or {}).get("VoicePersonalities", []))}
                            for v in raw if v.get("ShortName")]
        return self._voices

    def items(self):
        try:
            data = json.loads(self.index.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except (OSError, ValueError):
            return []

    def save_items(self, items):
        tmp = self.index.with_suffix(".tmp")
        tmp.write_text(json.dumps(items, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.index)

    def generate(self, text, voice, rate, pitch, volume, srt, title):
        if not self.busy.acquire(blocking=False):
            raise HttpError(409, "a narration is already being generated")
        try:
            try:
                engine = voice_engine.VoiceEngine(voice=voice, rate=rate, pitch=pitch, volume=volume, retries=2)
            except ValueError as exc:
                raise HttpError(400, str(exc))
            item_id = uuid.uuid4().hex[:12]
            audio = self.folder / f"{item_id}.mp3"
            subs = self.folder / f"{item_id}.srt" if srt else None
            started = time.monotonic()
            try:
                result = asyncio.run(engine.generate_audio(text, str(audio), str(subs) if subs else None))
            except ValueError as exc:
                raise HttpError(400, str(exc))
            except RuntimeError as exc:
                raise HttpError(502, str(exc)[:300])
            words = len(text.split())
            item = {"id": item_id, "title": title or " ".join(text.split()[:8])[:80], "voice": voice,
                    "rate": rate, "pitch": pitch, "volume": volume, "words": words, "chars": len(text),
                    "seconds": round(result.audio_bytes / BYTES_PER_SECOND, 1), "bytes": result.audio_bytes,
                    "srt": bool(subs), "created": datetime.now().isoformat(timespec="seconds"),
                    "took": round(time.monotonic() - started, 1), "excerpt": text[:280]}
            with self.lock:
                items = self.items()
                items.insert(0, item)
                self.save_items(items)
            return item
        finally:
            self.busy.release()

    def delete(self, item_id):
        with self.lock:
            items = self.items()
            kept = [i for i in items if i.get("id") != item_id]
            if len(kept) == len(items):
                raise HttpError(404, "no such narration")
            for suffix in (".mp3", ".srt"):
                (self.folder / f"{item_id}{suffix}").unlink(missing_ok=True)
            self.save_items(kept)

    def file(self, item_id, kind):
        if not ID_RE.fullmatch(item_id) or kind not in ("mp3", "srt"):
            raise HttpError(404, "not found")
        path = self.folder / f"{item_id}.{kind}"
        if not path.is_file():
            raise HttpError(404, "not found")
        item = next((i for i in self.items() if i.get("id") == item_id), {})
        ctype = "audio/mpeg" if kind == "mp3" else "text/plain; charset=utf-8"
        return path.read_bytes(), ctype, {"Content-Disposition": disposition(item.get("title", ""), kind)}


ASCII = str.maketrans("ıİşŞğĞçÇöÖüÜ", "iIsSgGcCoOuU")


def disposition(title, kind):
    """Content-Disposition for a narration's file. HTTP headers are Latin-1 only, so a title like
    "Kuşlar" gets an ASCII fallback name plus the real one in RFC 5987 form (filename*)."""
    name = re.sub(r"[^\w-]+", "-", title).strip("-")[:50] or "narration"
    plain = unicodedata.normalize("NFKD", name.translate(ASCII)).encode("ascii", "ignore").decode()
    plain = re.sub(r"[^A-Za-z0-9_-]+", "-", plain).strip("-") or "narration"
    return f"inline; filename=\"{plain}.{kind}\"; filename*=UTF-8''{quote(name)}.{kind}"


def parse_srt(text):
    """[{start, end, text}] in seconds, for following the narration."""
    cues = []
    for block in re.split(r"\r?\n\r?\n", text.strip()):
        lines = block.splitlines()
        times = next((ln for ln in lines if "-->" in ln), None)
        if not times:
            continue

        def seconds(stamp):
            h, m, s = stamp.strip().replace(",", ".").split(":")
            return int(h) * 3600 + int(m) * 60 + float(s)
        try:
            start, end = (seconds(x) for x in times.split("-->"))
        except ValueError:
            continue
        body = " ".join(lines[lines.index(times) + 1:]).strip()
        cues.append({"start": round(start, 3), "end": round(end, 3), "text": body})
    return cues


def build_app(studio: Studio) -> App:
    app = App(HERE / "static", max_body=128 * 1024)

    @app.get("/api/voices")
    def voices(query):
        return {"voices": studio.voices(), "default": voice_engine.DEFAULT_VOICE}

    @app.get("/api/library")
    def library(query):
        return {"items": studio.items(), "version": voice_engine.__version__}

    @app.get(r"/api/files/(?P<item_id>[0-9a-f]{12})\.(?P<kind>mp3|srt)")
    def files(query, item_id, kind):
        return studio.file(item_id, kind)

    @app.get(r"/api/cues/(?P<item_id>[0-9a-f]{12})")
    def cues(query, item_id):
        data, _, _ = studio.file(item_id, "srt")
        return parse_srt(data.decode("utf-8", "replace"))

    @app.post("/api/generate")
    def generate(body):
        text = field(body, "text", max_len=MAX_TEXT)
        return studio.generate(
            text, field(body, "voice", max_len=60), field(body, "rate", max_len=6, default="+0%", required=False),
            field(body, "pitch", max_len=7, default="+0Hz", required=False),
            field(body, "volume", max_len=6, default="+0%", required=False),
            field(body, "srt", bool, required=False, default=True), field(body, "title", required=False, max_len=80, default=""))

    @app.post("/api/library/delete")
    def delete(body):
        item_id = field(body, "id", max_len=12)
        if not ID_RE.fullmatch(item_id):
            raise HttpError(400, "bad id")
        studio.delete(item_id)
        return {"items": studio.items()}

    return app


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Zarathustra Web: narrate scripts in the browser (local only)")
    parser.add_argument("--port", type=int, default=8742)
    parser.add_argument("--dir", default="narrations", help="where narrations are kept (default: ./narrations)")
    args = parser.parse_args(argv)
    build_app(Studio(Path(args.dir).resolve())).serve(args.port, "Zarathustra Web")
    return 0


if __name__ == "__main__":
    sys.exit(main())
