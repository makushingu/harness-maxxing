"""Text-to-speech on this server for the voice mode (local voice).

Engine: Piper (https://github.com/OHF-Voice/piper1-gpl), run as a separate program from its own virtual
environment in state_dir('voice/tts') (it is GPL: never imported into this process). Voices are ONNX files
from the rhasspy/piper-voices catalogue, downloaded next to it. All public functions are blocking: call them
from a worker thread.

Used by the local voice of the voice mode (maxxing/voicecall.py), which says its replies sentence by sentence.
`spoken_text` turns markdown into plain sentences worth saying.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import select
import shutil
import subprocess
import threading
import time
import urllib.request
from pathlib import Path

from . import config, voice

log = logging.getLogger("maxxing.tts")

VOICES_URL = "https://huggingface.co/rhasspy/piper-voices/resolve/main"
# Voice id -> its model in the rhasspy/piper-voices catalogue (language/locale/name/quality), the speaker inside a
# model holding several, the language it speaks and a short name shown in Settings.
VOICES: dict[str, dict] = {
    "fr_FR-tom-medium": {"model": "fr_FR-tom-medium", "path": "fr/fr_FR/tom/medium", "lang": "fr", "name": "Tom"},
    "fr_FR-upmc-pierre": {"model": "fr_FR-upmc-medium", "path": "fr/fr_FR/upmc/medium", "speaker": 1, "lang": "fr",
                          "name": "Pierre"},
    "fr_FR-upmc-jessica": {"model": "fr_FR-upmc-medium", "path": "fr/fr_FR/upmc/medium", "speaker": 0,
                           "lang": "fr", "name": "Jessica"},
    "fr_FR-siwis-medium": {"model": "fr_FR-siwis-medium", "path": "fr/fr_FR/siwis/medium", "lang": "fr",
                           "name": "Siwis"},
    "fr_FR-gilles-low": {"model": "fr_FR-gilles-low", "path": "fr/fr_FR/gilles/low", "lang": "fr", "name": "Gilles"},
    "en_US-ryan-medium": {"model": "en_US-ryan-medium", "path": "en/en_US/ryan/medium", "lang": "en", "name": "Ryan"},
    "en_US-amy-medium": {"model": "en_US-amy-medium", "path": "en/en_US/amy/medium", "lang": "en", "name": "Amy"},
    "en_US-joe-medium": {"model": "en_US-joe-medium", "path": "en/en_US/joe/medium", "lang": "en", "name": "Joe"},
    "en_US-kathleen-medium": {"model": "en_US-kathleen-medium", "path": "en/en_US/kathleen/medium", "lang": "en",
                              "name": "Kathleen"},
    "de_DE-thorsten-medium": {"model": "de_DE-thorsten-medium", "path": "de/de_DE/thorsten/medium", "lang": "de",
                              "name": "Thorsten"},
    "de_DE-kerstin-medium": {"model": "de_DE-kerstin-medium", "path": "de/de_DE/kerstin/medium", "lang": "de",
                             "name": "Kerstin"},
    "es_ES-davefx-medium": {"model": "es_ES-davefx-medium", "path": "es/es_ES/davefx/medium", "lang": "es",
                            "name": "Dave"},
    "es_MX-ald-medium": {"model": "es_MX-ald-medium", "path": "es/es_MX/ald/medium", "lang": "es", "name": "Ald"},
    "zh_CN-chaowen-medium": {"model": "zh_CN-chaowen-medium", "path": "zh/zh_CN/chaowen/medium", "lang": "zh",
                             "name": "Chaowen"},
}
# Licence of each model's training data, from its MODEL_CARD in the catalogue (the product is sold under a commercial
# licence: only voices that allow it are listed. NOT listed: Japanese hi_fi_captain and Chinese xiao_ya (non-commercial),
# Chinese huayan (licence unknown)). Ryan is CC BY-NC-SA and Tom AGPL: kept for the installs that already use them (Joe, CC0, is the English default).
LICENSE = {
    "fr_FR-tom-medium": "AGPL-3.0", "fr_FR-upmc-medium": "CC BY-SA 4.0", "fr_FR-siwis-medium": "CC BY 4.0",
    "fr_FR-gilles-low": "CC0", "en_US-ryan-medium": "CC BY-NC-SA 4.0 (non-commercial)", "en_US-amy-medium": "see source",
    "en_US-joe-medium": "CC0", "en_US-kathleen-medium": "CC0", "de_DE-thorsten-medium": "CC0",
    "de_DE-kerstin-medium": "CC0", "es_ES-davefx-medium": "CC0", "es_MX-ald-medium": "Unlicense",
    "zh_CN-chaowen-medium": "CC0",
}
SHA256: dict[str, tuple[str, str]] = {   # model -> (sha256 of the .onnx, of the .onnx.json), checked after each download
    "de_DE-kerstin-medium": (
        "c56d70475fb99248a20e60dafbcd107475e60d7e01deec18ba65201d288d015d",
        "cf620f4fa16400f7e49d16b08fda3979d50f12d245870c0657e3b2e7ebf05081"),
    "de_DE-thorsten-medium": (
        "fd270eb3d1ebf91d763f8a0f949b1b1bebdfefaea18c3aaf8577dd34536e064f",
        "e5bb7410dcbbcc0be6f4544f6bc66612b315ab5cb3099ec44bb46d860bc7cca9"),
    "en_US-amy-medium": (
        "cf9ccdec59f05adee47173f6fb4d89e8b0c5f30c178748d2572fe4efd1d2724c",
        "27490c2197e3e7b566b051fc0b1dae21200e72b44c209731419effdbbe0789e5"),
    "en_US-joe-medium": (
        "abf4b998e34045cbd00eaf050de2de620f81ded6eb8b85a24b022a1c2b3f08d2",
        "9b91a652090ffa8a49e36569afa9acc8ead2b3a22a950e8e6ca11914f3e85d56"),
    "en_US-kathleen-medium": (
        "173115e17ff8efb7aa895a4957fb0bccf7c6d9048d82f8c5821902a68f959cc3",
        "9cb87b28715abfe6d73a70df52283fe29849950ecce74d2c36556db91d93c124"),
    "en_US-ryan-medium": (
        "33b53106e049f68a51f014e4fa10bf5a04e0f7d6668692dc05228cc4554c1d71",
        "d29061675e660113d51f81650e922134d94cab750271f9ce2bcb05121f925a60"),
    "es_ES-davefx-medium": (
        "d2c9224e122321aac3c33343957fff4d0f465226cb74c66b0f520ca3f8c0dd07",
        "7d82d069eccca0f87963bd23c33166fe1ef6d24a6b231543931bfe692397f256"),
    "es_MX-ald-medium": (
        "6ca4b9bc22b3fa19792c212822186fa0f34cb73c1bdced6be83e4038aa946e10",
        "94bd0137c7736b2b13ec5c04943e4a0a121b2793ad4bf20c64d625365839edc9"),
    "fr_FR-gilles-low": (
        "5cd711846720e261c2a176f6924c198a7424d0a75dd4b0a5357a5fb9cb739285",
        "5a47cc0789e91267d17666bbec842dd92950669271a09023eb6970ee364cf88a"),
    "fr_FR-siwis-medium": (
        "b1d946fd68d0347155fa59bce0a018924abbef3c1561181db45ca463d83963ef",
        "3b3efdbcdcae930c40d8255527170ec5c87bf05e510b67f53d75fd028df40f43"),
    "fr_FR-tom-medium": (
        "bf65074ccdeeeeaa832e75edb1c0a513c01c9a972bdf085ff8a6e71ea234fd41",
        "2f7f885ad5a0aad802e3cc24e4f57239febdcb142b4876de5d238094674361cc"),
    "fr_FR-upmc-medium": (
        "5fb1f33170653efe62f5d209d7c89743c5402e24e6010cb0b66cd39ec836e315",
        "ee6df9a4ee72b042c0f8dc666bf3045c8a0c126c71b7bc5e45d2c61bcbdf8954"),
    "zh_CN-chaowen-medium": (
        "83a5268616ad0aa2d3e2b67158824b5e23b24e0973473ce28859c059457b824e",
        "48477042ba5f07dc1f10ac535a25f21bb6a0f9c40581d2f6d0ce5f51a1d347a6"),
}
# Old ids (one model with several speakers was one voice): still accepted in settings.
ALIASES = {"fr_FR-upmc-medium": "fr_FR-upmc-pierre"}
DEFAULT_VOICE = {"fr": "fr_FR-tom-medium", "en": "en_US-joe-medium", "de": "de_DE-thorsten-medium",
                 "es": "es_ES-davefx-medium", "zh": "zh_CN-chaowen-medium"}
INSTALL_DEFAULT = ("fr", "en")      # installed by the first "Install"; the others on request (63 MB each)
# Languages of the interface with NO voice we may ship: Piper's only Japanese voice (hi_fi_captain) is CC BY-NC-SA
# (non-commercial), and this product may be used and redistributed commercially (AGPL). Said in Settings -> Voice.
NO_VOICE = ("ja",)
PIPER_SPEC = "piper-tts>=1.3,<2"
PIPER_ZH_SPEC = "piper-tts[zh]>=1.3,<2"   # Chinese voices turn text into pinyin first (g2pW + a tokenizer)
MAX_CHARS = 4000            # input of one request
KEEP_S = 600                # generated audio files are deleted after this

_lock = threading.Lock()
_install: dict = {"state": "idle"}
_install_lock = threading.Lock()


class TTSError(voice.VoiceError):
    def __init__(self, status: int, code: str, message: str, **extra: str):
        super().__init__(status, code, message)
        self.extra = extra                  # e.g. {"voice": id, "language": "de"} for a voice that can be installed


def root() -> Path:
    return config.state_dir("voice", "tts")


def piper_bin() -> Path:
    return root() / "venv" / "bin" / "piper"


def voice_file(vid: str) -> Path:
    vid = ALIASES.get(vid, vid)
    return root() / "voices" / f"{VOICES[vid]['model'] if vid in VOICES else vid}.onnx"


def installed_voices() -> list[str]:
    return [v for v in VOICES if voice_file(v).is_file() and voice_file(v).with_suffix(".onnx.json").is_file()]


def catalogue() -> list[dict]:
    return [{"id": v, "name": d["name"], "lang": d["lang"], "license": LICENSE.get(d["model"], "")}
            for v, d in VOICES.items()]


def status() -> dict:
    ready = piper_bin().is_file() and bool(installed_voices()) and bool(voice.ffmpeg_bin())
    langs = sorted({d["lang"] for d in VOICES.values()})
    return {"ready": ready, "engine": "piper", "voices": installed_voices(), "catalogue": catalogue(),
            "languages": langs, "no_voice": list(NO_VOICE), "install": dict(_install)}


# ---- install -------------------------------------------------------------------------------------------------
def _uv() -> str:
    for c in (shutil.which("uv"), str(Path.home() / ".local" / "bin" / "uv"), "/usr/local/bin/uv"):
        if c and Path(c).is_file():
            return c
    raise TTSError(500, "no_uv", "uv is not installed")


def _download(url: str, dest: Path, sha256: str | None = None) -> None:
    """Download `url` to `dest`; a file whose sha256 is not `sha256` is dropped (the catalogue is not trusted blindly:
    a voice is a program for onnxruntime)."""
    tmp = dest.with_suffix(dest.suffix + ".part")
    h = hashlib.sha256()
    try:
        with urllib.request.urlopen(url, timeout=60) as r, open(tmp, "wb") as out:
            while chunk := r.read(1024 * 1024):
                h.update(chunk)
                out.write(chunk)
        if sha256 and h.hexdigest() != sha256:
            raise TTSError(502, "tts_bad_checksum", f"{dest.name} does not match its pinned checksum")
        tmp.replace(dest)
    finally:
        tmp.unlink(missing_ok=True)


def _have_zh() -> bool:
    py = root() / "venv" / "bin" / "python"
    return subprocess.run([str(py), "-I", "-c", "import g2pw, transformers"], capture_output=True).returncode == 0


def _prepare_zh() -> None:
    """Chinese voices need Piper's [zh] extra and its pinyin model (153 MB, downloaded by Piper itself into the
    worker's folder): fetched now, not inside the first sentence (30 s limit)."""
    py = str(root() / "venv" / "bin" / "python")
    if not _have_zh():
        subprocess.run([_uv(), "pip", "install", "-q", "-p", py, PIPER_ZH_SPEC], check=True, capture_output=True,
                       timeout=900)
    code = ("from pathlib import Path; from piper.phonemize_chinese import ChinesePhonemizer; "
            "ChinesePhonemizer(Path('g2pW'))")
    subprocess.run([py, "-I", "-c", code], check=True, capture_output=True, timeout=900, cwd=str(root()))


def install(voices: list[str] | None = None) -> dict:
    """Create the Piper environment (once) and download the voices. Blocking (about 1 minute)."""
    want = [ALIASES.get(v, v) for v in (voices or [DEFAULT_VOICE[x] for x in INSTALL_DEFAULT])]
    want = [v for v in want if v in VOICES]
    _install.update(state="running", started=time.time(), error=None)
    try:
        if not piper_bin().is_file():
            venv = root() / "venv"
            subprocess.run([_uv(), "venv", "-q", "-p", "3.12", str(venv)], check=True, capture_output=True, timeout=300)
            subprocess.run([_uv(), "pip", "install", "-q", "-p", str(venv / "bin" / "python"), PIPER_SPEC],
                           check=True, capture_output=True, timeout=600)
        (root() / "voices").mkdir(parents=True, exist_ok=True)
        for vid in want:
            m = VOICES[vid]
            sums = SHA256.get(m["model"])
            for i, suf in enumerate((".onnx", ".onnx.json")):
                dest = root() / "voices" / f"{m['model']}{suf}"
                if not dest.is_file():
                    _download(f"{VOICES_URL}/{m['path']}/{m['model']}{suf}", dest, sums[i] if sums else None)
            if m["lang"] == "zh":
                _prepare_zh()
        _install.update(state="done", ended=time.time())
    except subprocess.CalledProcessError as e:
        _install.update(state="failed", error=(e.stderr or b"").decode(errors="replace")[-400:] or str(e))
    except subprocess.TimeoutExpired:
        _install.update(state="failed", error="timeout")
    except Exception as e:  # network, disk, checksum
        _install.update(state="failed", error=str(e))
    return status()


def start_install(voices: list[str] | None = None) -> dict:
    # "running" is set under the lock BEFORE the thread starts: set after, it hid an install that failed at once
    # (stuck "running" until a restart), and two clicks at once started two installs on the same files.
    with _install_lock:
        start = _install.get("state") != "running"
        if start:
            _install.update(state="running", started=time.time(), error=None)
    if start:
        threading.Thread(target=install, args=(voices,), daemon=True, name="tts-install").start()
    return status()


# ---- what is said --------------------------------------------------------------------------------------------
_FENCE = re.compile(r"```.*?(?:```|$)", re.S)
_TABLE = re.compile(r"(?m)^[ \t]*\|.*\|[ \t]*$\n?")         # [ \t], not \s: \s crossed empty lines (O(n²))
_IMG = re.compile(r"!\[[^][\n]{0,500}\]\([^()\n]{0,500}\)")    # no [ or ( inside: a run of them is not O(n²)
_LINK = re.compile(r"\[([^][\n]{1,500})\]\([^()\n]{0,500}\)")
_URL = re.compile(r"https?://\S+")
_PATH = re.compile(r"(?<![\w.])(?:~|\.{1,2})?/(?:[\w.@+-]+/)+[\w.@+-]*")
_CODE = re.compile(r"`([^`\n]{1,40})`|`[^`\n]*`")
_MARK = re.compile(r"(?m)^\s{0,3}(?:#{1,6}\s+|>\s?|[-*+]\s+|\d+[.)]\s+)")
_EMPH = re.compile(r"(\*\*|__|\*|_|~~)(?=\S)([^\n]{1,300}?)(?<=\S)\1")   # bounded: an unclosed _ or * is not O(n²)
_EMOJI = re.compile("[\U0001F300-\U0001FAFF☀-➿️‍]")


def spoken_text(md: str) -> str:
    """Markdown answer -> plain sentences worth saying."""
    s = _FENCE.sub(" ", md or "")
    s = _TABLE.sub(" ", s)
    s = _IMG.sub(" ", s)
    s = _LINK.sub(r"\1", s)
    s = _URL.sub(" ", s)
    s = _PATH.sub(lambda m: " " + (Path(m.group(0)).name or "") + " ", s)
    s = _CODE.sub(lambda m: m.group(1) or " ", s)
    s = _MARK.sub("", s)
    s = _EMPH.sub(r"\2", s)
    s = _EMOJI.sub("", s)
    s = re.sub(r"(?<!\s)\s*[—–]\s*", ", ", s)          # (?<!\s): a run of spaces is scanned once, not O(n²)
    s = re.sub(r"(?m)^[ \t]*[:·|]+[ \t]*", "", s)
    lines = [ln.strip() for ln in s.splitlines() if ln.strip()]
    s = " ".join(ln if ln[-1] in ".!?:;," else ln + "." for ln in lines)
    return re.sub(r"\s{2,}", " ", s).strip()


def _cut(text: str, n: int, ragged: bool = False) -> str:
    """`text` cut to at most `n` characters, on the last whole sentence (or word + "…"). `ragged`: the text itself
    was cut from a longer one, so its end is never a real sentence end: it is cut even when short enough."""
    if len(text) <= n and not ragged:
        return text
    part, n = text[:n], min(n, len(text))
    end = max(part.rfind(". "), part.rfind("? "), part.rfind("! "))
    return part[: end + 1] if end > n // 3 else part.rsplit(" ", 1)[0] + "…"


_STOP = {
    "en": "the is are and you to of with for not it this that have was will can",
    "fr": "le les des est une pour pas je et du sur avec dans qui nous vous ce sont mais",
    "de": "der die das und ist nicht ich du mit für ein eine zu den dem auf sich auch von wir",
    "es": "el los las una por para con se del y como pero muy más está son tiene",
}
_STOP_RE = {k: re.compile(r"\b(?:%s)\b" % "|".join(v.split())) for k, v in _STOP.items()}
_KANA = re.compile("[\u3040-\u30ff]")
_HAN = re.compile("[\u3400-\u9fff]")
_LATIN = re.compile("[A-Za-zÀ-ÿ]")


def detect_language(text: str) -> str | None:
    """The language of `text` (en, fr, de, es, zh, ja) when it is plain, else None: by script (kana = Japanese, Han
    = Chinese), then by common words. Never a guess on a short or mixed text: the caller falls back to the
    language it knows (the interface's, the call's)."""
    t = text[:4000]
    kana, han, latin = len(_KANA.findall(t)), len(_HAN.findall(t)), len(_LATIN.findall(t))
    if kana >= 2 and kana + han >= latin / 2:
        return "ja"
    if han >= 2 and han >= latin / 3:
        return "zh"
    low = t.lower()
    score = {k: len(r.findall(low)) for k, r in _STOP_RE.items()}
    score["es"] += 2 * len(re.findall(r"[ñ¿¡]", low))
    score["de"] += 2 * len(re.findall(r"[ß]", low))
    best = sorted(score.items(), key=lambda kv: -kv[1])
    (k1, n1), (_, n2) = best[0], best[1]
    return k1 if n1 >= 2 and n1 > n2 else None


def _lang(text: str) -> str:
    """fr or en, the two languages every install has (the fallback of the voice mode)."""
    low = text.lower()
    return "fr" if len(_STOP_RE["fr"].findall(low)) >= len(_STOP_RE["en"].findall(low)) else "en"


# ---- synthesis -----------------------------------------------------------------------------------------------
def out_dir() -> Path:
    d = config.state_dir("voice", "tts", "out")
    now = time.time()
    for f in [*d.glob("*.mp3"), *d.glob("*.wav"), *d.glob("*.ogg")]:
        try:
            if now - f.stat().st_mtime > KEEP_S:
                f.unlink()
        except OSError:
            pass
    return d


def pick_voice(text: str, wanted: str | None = None, lang: str | None = None, strict: bool = False) -> str:
    """The voice to use for `text`: `wanted` when installed and it speaks the text's language, else the default
    voice of that language (an English sentence is never read by a French voice). The language is the text's own
    when it is plain (detect_language), else `lang` (the call's, the interface's), else fr / en by words.
    `strict`: a language without an installed voice raises (409 voice_missing: it can be installed, 422
    no_voice: none we may ship) instead of falling back to another language's voice."""
    have = installed_voices()
    if not have:
        raise TTSError(409, "tts_not_ready", "Spoken replies are not installed")
    lang = detect_language(text) or (lang if lang in DEFAULT_VOICE or lang in NO_VOICE else None) or _lang(text)
    wanted = ALIASES.get(wanted or "", wanted)
    if wanted in have and VOICES[wanted]["lang"] == lang:
        return wanted
    vid = DEFAULT_VOICE.get(lang)
    if vid in have:
        return vid
    same = [v for v in have if VOICES[v]["lang"] == lang]
    if same:
        return same[0]
    if strict:
        if lang in NO_VOICE or lang not in DEFAULT_VOICE:
            raise TTSError(422, "tts_no_voice", f"No voice for '{lang}'", language=lang)
        raise TTSError(409, "tts_voice_missing", f"The '{lang}' voice is not installed", language=lang,
                       voice=DEFAULT_VOICE[lang])
    return wanted if wanted in have else have[0]


_worker: subprocess.Popen | None = None
_worker_used = 0.0
WORKER_IDLE_S = 600


def _stop_worker() -> None:
    global _worker
    w, _worker = _worker, None
    if w is not None:
        try:
            w.stdin.close()  # type: ignore[union-attr]
            w.wait(timeout=3)
        except Exception:
            w.kill()


def _reap_worker() -> None:
    with _lock:
        if _worker is not None and time.time() - _worker_used > WORKER_IDLE_S:
            _stop_worker()
    if _worker is not None:
        t = threading.Timer(60, _reap_worker)
        t.daemon = True
        t.start()


def _get_worker() -> subprocess.Popen:
    """The Piper worker (tts_worker.py), started on first use and stopped after WORKER_IDLE_S without use."""
    global _worker
    if _worker is None or _worker.poll() is not None:
        script = Path(__file__).with_name("tts_worker.py")
        _worker = subprocess.Popen([str(root() / "venv" / "bin" / "python"), "-I", str(script)],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                   text=True, bufsize=1, cwd=str(root()))
        t = threading.Timer(60, _reap_worker)
        t.daemon = True
        t.start()
    return _worker


SYNTH_TIMEOUT_S = 30                                 # one sentence (the first one also loads its model)


def synth(text: str, voice_id: str | None = None, speed: float = 1.0, lang: str | None = None,
          strict: bool = False) -> dict:
    """Plain text (one or a few sentences) -> {file: WAV name in out_dir(), seconds, voice}. Raises TTSError."""
    if not (root() / "venv" / "bin" / "python").is_file():
        raise TTSError(409, "tts_not_ready", "Spoken replies are not installed")
    vid = pick_voice(text, voice_id, lang, strict)
    t0 = time.time()
    try:
        out = _synth(text, vid, speed)
    except TTSError:
        _count(text, t0, 0, ok=False)
        raise
    _count(text, t0, out["seconds"])
    return out


def _count(text: str, t0: float, seconds: float, ok: bool = True) -> None:
    """A reading aloud by Piper, for the Usage tab of the Local models page (local_models_usage)."""
    from . import local_models_usage
    local_models_usage.record("harness/piper", ok=ok, ms=(time.time() - t0) * 1000, audio_s=seconds or 0,
                              chars=len(text[:MAX_CHARS]))


def _synth(text: str, vid: str, speed: float) -> dict:
    global _worker_used
    wav = out_dir() / f"say-{time.time_ns()}.wav"
    req = {"text": " ".join(text[:MAX_CHARS].split()), "model": str(voice_file(vid)), "out": str(wav),
           "length": round(1.0 / max(0.6, min(1.6, speed or 1.0)), 2), "speaker": VOICES[vid].get("speaker")}
    with _lock:
        _worker_used = time.time()
        for _ in (1, 2):                       # a dead worker is started again once
            w = _get_worker()
            try:
                w.stdin.write(json.dumps(req) + "\n")  # type: ignore[union-attr]
                w.stdin.flush()                      # type: ignore[union-attr]
                # A worker that hangs never holds the lock (and every call's voice) for good
                ready, _, _ = select.select([w.stdout], [], [], SYNTH_TIMEOUT_S)
                if not ready:
                    _stop_worker()
                    raise TTSError(504, "tts_timeout", "The voice took too long to answer")
                line = w.stdout.readline()           # type: ignore[union-attr]
            except (OSError, ValueError):
                line = ""
            if line:
                break
            _stop_worker()
    try:
        out = json.loads(line or "{}")
    except ValueError:
        out = {}
    if not out.get("ok") or not wav.is_file():
        raise TTSError(500, "tts_failed", str(out.get("error") or "the voice could not be generated")[:300])
    return {"file": wav.name, "seconds": out.get("seconds") or 0, "voice": vid}


# ---- reading a whole answer ----------------------------------------------------------------------------------
LISTEN_CHARS = 6000          # the web "Listen" button reads this much of an answer (about 6 minutes)
VOICE_NOTE_CHARS = 1500      # a Telegram voice note: about 1.5 minutes, the text follows in full
CHUNK_CHARS = 280            # one synthesis = about 3 sentences: the first sound comes fast, a stop wastes little
_sentence = re.compile(r"(?<=[.!?。！？])\s+|(?<=[。！？])")
_said: dict[str, tuple[float, dict]] = {}     # (chunk, voice, speed) -> the WAV of the last ten minutes
_said_lock = threading.Lock()                 # two Listen at once (or one and a Telegram voice note)


def language_of(plain: str, hint: str | None = None) -> str:
    """The language a whole answer is read in: its own when plain, else the hint (interface), else fr / en."""
    return detect_language(plain) or (hint if hint in DEFAULT_VOICE or hint in NO_VOICE else None) or _lang(plain)


def chunks(text: str, limit: int = LISTEN_CHARS) -> tuple[list[str], bool]:
    """Markdown answer -> (pieces of about CHUNK_CHARS to say one after the other, cut?)."""
    md = text or ""
    over = len(md) > limit * 2
    head = md[: limit * 2]                                # never the whole of a huge answer: only its start is said
    if over:                                              # never half a word: cut on the last space
        end = max(head.rfind(" "), head.rfind("\n"))
        if end <= len(head) // 2:                         # no space near the end (Chinese, Japanese): a stop
            end = max(head.rfind(c) for c in "。！？.!?") + 1
        if end > len(head) // 2:
            head = head[:end]
    plain = spoken_text(head)
    cut = len(plain) > limit or over
    plain = _cut(plain, limit, ragged=over) if cut else plain
    out: list[str] = []
    cur = ""
    for sent in _sentence.split(plain):
        while len(sent) > CHUNK_CHARS * 1.5:              # a sentence without a stop: cut at a space
            head = sent[:CHUNK_CHARS].rsplit(" ", 1)[0] if " " in sent[:CHUNK_CHARS] else sent[:CHUNK_CHARS]
            out.append(head)
            sent = sent[len(head):].lstrip()
        if cur and len(cur) + len(sent) + 1 > CHUNK_CHARS:
            out.append(cur)
            cur = ""
        cur = f"{cur} {sent}".strip()
    if cur:
        out.append(cur)
    return [c for c in out if c.strip()], cut


def say_cached(text: str, voice_id: str | None, speed: float, lang: str | None, strict: bool = True) -> dict:
    """synth(), reusing the WAV of the same words said in the same voice in the last ten minutes (listening twice
    to one answer, a Telegram note then the web)."""
    vid = pick_voice(text, voice_id, lang, strict)
    key = f"{vid}|{round(speed or 1.0, 2)}|{text}"
    with _said_lock:
        hit = _said.get(key)
    if hit and time.time() - hit[0] < KEEP_S - 60 and (out_dir() / hit[1]["file"]).is_file():
        return hit[1]
    out = synth(text, vid, speed, lang, strict)
    now = time.time()
    with _said_lock:
        for k in [k for k, (t, _) in _said.items() if now - t > KEEP_S]:
            _said.pop(k, None)
        _said[key] = (now, out)
    return out


def voice_note(text: str, voice_id: str | None = None, speed: float = 1.0, lang: str | None = None,
               limit: int = VOICE_NOTE_CHARS) -> dict:
    """Markdown answer -> {file: OGG/Opus name in out_dir() (what Telegram plays as a voice note), seconds, voice,
    cut}: the first `limit` characters of what is worth saying. Raises TTSError (nothing to say, no voice, ffmpeg)."""
    ff = voice.ffmpeg_bin()
    if not ff:
        raise TTSError(503, "no_ffmpeg", "ffmpeg is missing")
    parts, cut = chunks(text, limit)
    if not parts:
        raise TTSError(422, "tts_nothing_to_say", "Nothing to read aloud")
    # one voice for the whole note: the language of the beginning (the same text, so the same detection)
    lang = language_of(" ".join(parts), lang)
    first = say_cached(parts[0], voice_id, speed, lang)
    wavs = [first] + [say_cached(p, first["voice"], speed, lang) for p in parts[1:]]
    d = out_dir()
    dest = d / f"note-{time.time_ns()}.ogg"
    lst = d / f"{dest.stem}.txt"
    lst.write_text("".join(f"file '{(d / w['file']).as_posix()}'\n" for w in wavs))
    try:
        r = subprocess.run([ff, "-loglevel", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(lst), "-c:a",
                            "libopus", "-b:a", "32k", "-ar", "48000", "-ac", "1", "-application", "voip", str(dest)],
                           capture_output=True, timeout=120)
    finally:
        lst.unlink(missing_ok=True)
    if r.returncode != 0 or not dest.is_file():
        dest.unlink(missing_ok=True)
        raise TTSError(500, "tts_failed", (r.stderr or b"").decode(errors="replace")[-300:] or "ffmpeg failed")
    return {"file": dest.name, "seconds": round(sum(w["seconds"] for w in wavs), 1), "voice": first["voice"],
            "cut": cut}
