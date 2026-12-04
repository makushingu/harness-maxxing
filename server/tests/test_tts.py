from maxxing import tts


def test_spoken_text_drops_code_links_and_markdown():
    md = ("Done. **Tests**: 12 pass ✅\n\n```bash\nnpm run build\n```\n- File `/srv/acme/web/App.tsx` changed — see "
          "[the PR](https://example.com/pr/1)\n| a | b |\n|---|---|\nShall I push?")
    assert tts.spoken_text(md) == "Done. Tests: 12 pass. File App.tsx changed, see the PR. Shall I push?"


def test_cut_stops_at_a_sentence():
    assert tts._cut("One. Two three four. Five six seven eight nine.", 25) == "One. Two three four."


def test_synth_needs_the_engine(tmp_path, monkeypatch):
    monkeypatch.setenv("MAXXING_STATE", str(tmp_path))
    import pytest
    with pytest.raises(tts.TTSError) as e:
        tts.synth("hello")
    assert e.value.code == "tts_not_ready"


def test_a_voice_only_reads_its_language(tmp_path, monkeypatch):
    monkeypatch.setattr(tts, "installed_voices", lambda: ["fr_FR-upmc-pierre", "fr_FR-tom-medium", "en_US-ryan-medium"])
    assert tts.pick_voice("Je regarde ça tout de suite.", "fr_FR-upmc-pierre") == "fr_FR-upmc-pierre"
    assert tts.pick_voice("I am looking at it, give me a second.", "fr_FR-upmc-pierre") == "en_US-ryan-medium"
    assert tts.pick_voice("Je regarde ça.", "fr_FR-upmc-medium") == "fr_FR-upmc-pierre"   # old id
    assert tts.VOICES["fr_FR-upmc-pierre"]["speaker"] == 1


def test_a_hanging_voice_worker_fails_the_sentence_instead_of_blocking(tmp_path, monkeypatch):
    """A Piper worker that never answers: the sentence fails after SYNTH_TIMEOUT_S, the worker is stopped and the
    next sentence is not stuck behind it (the lock is free)."""
    import stat
    import time
    import pytest
    monkeypatch.setattr(tts, "root", lambda: tmp_path / "tts")
    monkeypatch.setattr(tts, "out_dir", lambda: tmp_path)
    py = tts.root() / "venv" / "bin" / "python"
    py.parent.mkdir(parents=True)
    py.write_text("#!/bin/sh\nexec sleep 30\n")
    py.chmod(py.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setattr(tts, "SYNTH_TIMEOUT_S", 0.5)
    monkeypatch.setattr(tts, "pick_voice", lambda *a, **k: next(iter(tts.VOICES)))
    t0 = time.time()
    with pytest.raises(tts.TTSError) as e:
        tts.synth("bonjour")
    assert e.value.code == "tts_timeout" and time.time() - t0 < 5
    assert tts._lock.acquire(timeout=1)
    tts._lock.release()
    assert tts._worker is None or tts._worker.poll() is not None


def test_an_install_that_fails_at_once_is_never_left_running(mx, monkeypatch):
    import threading
    monkeypatch.setattr(tts, "_install", {"state": "idle"})

    def fail(voices=None):
        tts._install.update(state="failed", error="no uv")

    monkeypatch.setattr(tts, "install", fail)
    for _ in range(50):
        tts.start_install()
        for t in threading.enumerate():
            if t.name == "tts-install":
                t.join()
        assert tts._install["state"] == "failed"


def test_two_installs_at_once_start_one_thread(mx, monkeypatch):
    import threading
    import time
    monkeypatch.setattr(tts, "_install", {"state": "idle"})
    started, release = [], threading.Event()

    def slow(voices=None):
        started.append(1)
        release.wait(5)
        tts._install.update(state="done")

    monkeypatch.setattr(tts, "install", slow)
    go = threading.Barrier(16)
    threads = [threading.Thread(target=lambda: (go.wait(), tts.start_install())) for _ in range(16)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    time.sleep(0.1)
    release.set()
    for t in threading.enumerate():
        if t.name == "tts-install":
            t.join()
    assert len(started) == 1


def test_every_catalogue_voice_is_pinned_and_licensed():
    for vid, d in tts.VOICES.items():
        assert d["model"] in tts.SHA256 and all(len(h) == 64 for h in tts.SHA256[d["model"]]), vid
        assert d["model"] in tts.LICENSE, vid
    assert set(tts.DEFAULT_VOICE) == {"fr", "en", "de", "es", "zh"}
    assert not any("NC" in tts.LICENSE[tts.VOICES[v]["model"]] for v in tts.DEFAULT_VOICE.values())   # no default forbids commercial use


def test_a_download_with_the_wrong_checksum_is_dropped(tmp_path, monkeypatch):
    import io
    import pytest
    monkeypatch.setattr(tts.urllib.request, "urlopen", lambda *a, **k: io.BytesIO(b"voice"))
    dest = tmp_path / "v.onnx"
    with pytest.raises(tts.TTSError) as e:
        tts._download("https://x/v.onnx", dest, "0" * 64)
    assert e.value.code == "tts_bad_checksum" and not dest.exists() and not list(tmp_path.glob("*.part"))
    import hashlib
    tts._download("https://x/v.onnx", dest, hashlib.sha256(b"voice").hexdigest())
    assert dest.read_bytes() == b"voice"


def test_detect_language():
    d = tts.detect_language
    assert d("Hello, your answer is ready and the tests are passing.") == "en"
    assert d("Bonjour, votre réponse est prête et les tests passent avec succès.") == "fr"
    assert d("Hallo, die Antwort ist fertig und das ist nicht schlecht.") == "de"
    assert d("Hola, tu respuesta está lista y los tests pasan con éxito.") == "es"
    assert d("你好，我是助手。你的回答已经准备好了。") == "zh"
    assert d("こんにちは、答えの準備ができました。") == "ja"
    assert d("OK") is None and d("main.py 42") is None


def test_a_voice_per_language_and_what_is_missing(monkeypatch):
    import pytest
    monkeypatch.setattr(tts, "installed_voices", lambda: ["fr_FR-tom-medium", "en_US-ryan-medium", "de_DE-thorsten-medium"])
    assert tts.pick_voice("Hallo, die Antwort ist fertig und das ist gut.") == "de_DE-thorsten-medium"
    assert tts.pick_voice("OK", lang="de") == "de_DE-thorsten-medium"             # the hint when the text says nothing
    assert tts.pick_voice("Hello, the answer is ready and you can read it.", lang="fr") == "en_US-ryan-medium"
    with pytest.raises(tts.TTSError) as e:
        tts.pick_voice("Hola, tu respuesta está lista y los tests pasan.", strict=True)
    assert (e.value.code, e.value.extra["voice"]) == ("tts_voice_missing", "es_ES-davefx-medium")
    with pytest.raises(tts.TTSError) as e:
        tts.pick_voice("こんにちは、答えの準備ができました。", strict=True)
    assert e.value.code == "tts_no_voice"
    assert tts.pick_voice("こんにちは、答えの準備ができました。") == "fr_FR-tom-medium"    # a call never fails on it


def _lines(r):
    import json
    return [json.loads(ln) for ln in r.text.splitlines() if ln.strip()]


def test_listen_reads_an_answer_piece_by_piece(client, monkeypatch):
    said = []

    def fake(text, voice_id, speed, lang, strict=True):
        said.append((text, lang))
        return {"file": f"say-{len(said)}.wav", "seconds": 1.5, "voice": "de_DE-thorsten-medium"}

    monkeypatch.setattr(tts, "say_cached", fake)
    md = "# Titel\\n\\nHallo, die Antwort ist fertig und das ist nicht schlecht. " * 1 + "```bash\\nrm -rf x\\n```\\nSiehe [Link](https://x.y)."
    md = md.replace("\\n", "\n")
    r = client.post("/api/voice/speak", json={"text": md, "language": "fr-FR"})
    assert r.status_code == 200
    ls = _lines(r)
    assert ls[0]["language"] == "de" and ls[0]["parts"] == 1 and ls[0]["cut"] is False
    assert ls[1]["url"] == "/api/voice/said/say-1.wav" and "rm -rf" not in ls[1]["say"] and "Link" in ls[1]["say"]
    assert ls[-1] == {"done": True} and said[0][1] == "de"


def test_listen_says_why_it_cannot(client, monkeypatch):
    def missing(*a, **k):
        raise tts.TTSError(409, "tts_voice_missing", "The 'es' voice is not installed", language="es", voice="es_ES-davefx-medium")

    monkeypatch.setattr(tts, "say_cached", missing)
    ls = _lines(client.post("/api/voice/speak", json={"text": "Hola, tu respuesta está lista y los tests pasan."}))
    assert ls == [{"error": "The 'es' voice is not installed", "code": "tts_voice_missing", "language": "es",
                   "voice": "es_ES-davefx-medium"}]
    assert client.post("/api/voice/speak", json={"text": "```x```"}).status_code == 422
    assert client.put("/api/voice/settings", json={"listen": False}).json()["settings"]["listen"] is False
    r = client.post("/api/voice/speak", json={"text": "Hello there, how are you doing today?"})
    assert r.status_code == 403 and r.json()["error"] == "listen_off"


def test_chunks_cut_long_answers_at_sentences():
    parts, cut = tts.chunks("Une phrase assez longue pour le test. " * 300, 1000)
    assert cut and all(len(p) <= tts.CHUNK_CHARS * 1.5 + 10 for p in parts) and sum(map(len, parts)) <= 1000
    assert tts.chunks("```py\nx\n```") == ([], False)
    assert tts.chunks("Un. Deux. Trois.") == (["Un. Deux. Trois."], False)



def test_a_cut_answer_never_ends_on_half_a_word():
    """Only the start of a huge answer is read: when its spoken text (code removed) is short, the cut still ended
    mid-word with a period added ("Le chat dor.")."""
    md = "```\n" + "x" * 11000 + "\n```\n" + "Le chat dort sur le canapé. " * 200
    for limit in (tts.LISTEN_CHARS, 5600, 5603, 5607):
        parts, cut = tts.chunks(md, limit)
        assert cut and parts
        assert parts[-1].endswith(("Le chat dort sur le canapé.", "…")), parts[-1][-40:]


def test_a_long_answer_with_unclosed_emphasis_is_read_fast():
    """An unclosed _ or * rescanned the whole line for each one (O(n²), the GIL held): 100000 characters froze the
    server for about 36 s. Only the start of the answer is read, and an emphasis is bounded."""
    import time
    t0 = time.monotonic()
    parts, cut = tts.chunks("_a " * 33333)
    assert time.monotonic() - t0 < 3
    assert parts and cut
    assert tts.spoken_text("Some **bold** and _italic_ words") == "Some bold and italic words."


def test_two_listens_at_once_share_the_cache_without_error(tmp_path, monkeypatch):
    """say_cached purged its cache while another thread wrote to it: dictionary changed size during iteration."""
    import itertools
    import sys
    import threading
    n = itertools.count()
    monkeypatch.setattr(tts, "pick_voice", lambda *a, **k: "v")
    monkeypatch.setattr(tts, "synth", lambda *a, **k: {"file": f"{next(n)}.wav"})
    monkeypatch.setattr(tts, "_said", {f"old{i}": (0.0, {"file": "x"}) for i in range(2000)})
    errors: list[BaseException] = []

    def many(t: int) -> None:
        try:
            for i in range(800):
                tts.say_cached(f"{t}-{i}", None, 1.0, "en")
        except BaseException as e:  # noqa: BLE001
            errors.append(e)
    threads = [threading.Thread(target=many, args=(t,)) for t in range(8)]
    old = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)                     # switch threads often: the race shows at once
    try:
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    finally:
        sys.setswitchinterval(old)
    assert not errors


def test_the_table_pattern_is_linear_on_empty_lines():
    """\\s* in the table pattern crossed line breaks: every start of line rescanned all the empty lines after it."""
    import time
    t0 = time.monotonic()
    assert tts._TABLE.sub("", "\n" * 12000) == "\n" * 12000
    assert time.monotonic() - t0 < 0.05
    assert tts.spoken_text("Before.\n  | a | b |  \n|---|---|\nAfter.") == "Before. After."


def test_a_long_answer_without_spaces_is_still_read():
    """The cut of a huge answer looked for the last space only: Chinese or Japanese text (no space) became "…"."""
    parts, cut = tts.chunks("这是一个很长的回答，没有空格。" * 1000)
    assert cut and len(parts) > 1 and all(p and p != "…" for p in parts)
    parts, cut = tts.chunks("これは長い答えです。" * 700, 1500)
    assert cut and len(parts) > 3


def test_spoken_text_is_linear_on_blank_lines_and_brackets():
    """The dash pattern rescanned every run of blank lines from each of its positions, the link and image patterns
    every run of [: about 2 s of CPU for 20 000 characters."""
    import time
    for md in ("|" + "\n" * 20000 + "x", "[" * 20000, "![" * 10000, " " * 20000 + "—"):
        t0 = time.monotonic()
        tts.spoken_text(md)
        assert time.monotonic() - t0 < 0.05, md[:5]
    assert tts.spoken_text("A — b and [the doc](https://x.y/z) ![img](a.png)") == "A, b and the doc."
