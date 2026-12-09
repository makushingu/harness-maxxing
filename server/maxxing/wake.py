"""Wake word: saying a phrase of the owner's choice starts the voice mode of the open session, hands free.

Off by default (Settings -> Voice -> Voice mode: `voice_call.wake`, with `voice_call.wake_phrase`). While it is on
and a Harness tab is visible, the page listens to the microphone and sends each short burst of speech (at most
MAX_SECONDS, cut by its own level meter: silence is never sent) to POST /api/voice/wake. The server transcribes it
with its LOCAL Whisper only (voice.py `local`, never a speech API: nothing heard leaves the server, and nothing is
kept: the audio is deleted at once, the transcript is not logged) and says whether it starts with the phrase. The
words said after the phrase come back (`rest`): the call starts with them.

Any phrase in any language Whisper knows ("Hey Harness", "OK maison"): no trained model, no extra download. A match
is forgiving (Whisper writes "Hey, Harness!" or "hey harnes"): accents, case and punctuation are ignored and each
word may be a little off (difflib ratio WORD_RATIO).
"""
from __future__ import annotations

import difflib
import re
import unicodedata
from pathlib import Path

MAX_SECONDS = 6              # a burst longer than this is not a wake phrase (the page never sends more)
MAX_BYTES = 512 * 1024
PHRASE_MAX = 40              # characters of the phrase
WORDS = (1, 5)               # words of the phrase
WORD_RATIO = 0.75            # how close each heard word must be to the phrase's
LEAD_WORDS = 2               # words heard before the phrase that are still accepted ("euh, hey Harness")


class WakeError(ValueError):
    pass


def norm(text: str) -> str:
    """Lower case, no accents, no punctuation, single spaces."""
    t = unicodedata.normalize("NFKD", str(text or "").lower().replace("’", "'"))
    t = "".join(c for c in t if not unicodedata.combining(c))
    return " ".join(re.sub(r"[^\w]+", " ", t).split())


def check_phrase(phrase: str) -> str:
    """The phrase as stored (trimmed), or WakeError."""
    p = " ".join(str(phrase or "").split())
    if len(p) > PHRASE_MAX:
        raise WakeError(f"the wake phrase is limited to {PHRASE_MAX} characters")
    n = len(norm(p).split())
    if p and not WORDS[0] <= n <= WORDS[1]:
        raise WakeError(f"the wake phrase has {WORDS[0]} to {WORDS[1]} words")
    if p and len(norm(p).replace(" ", "")) < 4:
        raise WakeError("the wake phrase is too short: it would start the voice mode at any word")
    return p


def match(phrase: str, heard: str) -> tuple[bool, str]:
    """Does `heard` start with `phrase` (after at most LEAD_WORDS other words)? -> (matched, the words after it)."""
    want = norm(phrase).split()
    words = norm(heard).split()
    raw = str(heard or "").split()
    if not want or not words:
        return False, ""
    for start in range(0, min(LEAD_WORDS, max(len(words) - len(want), 0)) + 1):
        got = words[start:start + len(want)]
        if len(got) < len(want):
            break
        if all(difflib.SequenceMatcher(None, w, g).ratio() >= WORD_RATIO for w, g in zip(want, got)):
            end = start + len(want)
            return True, _after(raw, words, end).strip(" ,.;:!?-")
    # Whisper may glue two words ("heyharness") or split one ("har ness"): the phrase without spaces against the
    # first one to len(want) + 1 words heard, without spaces
    want_flat = "".join(want)
    for n in range(1, len(want) + 2):
        if n != len(want) and n <= len(words) and \
                difflib.SequenceMatcher(None, want_flat, "".join(words[:n])).ratio() >= 0.88:
            return True, _after(raw, words, n).strip(" ,.;:!?-")
    return False, ""


def _after(raw: list[str], words: list[str], n: int) -> str:
    """The words heard after the first n normalized ones, as written (a lone dash or a "what's" counts as zero or two
    normalized words, so the raw words are counted one by one); the normalized words when n falls inside one."""
    count = 0
    for i, w in enumerate(raw):
        k = len(norm(w).split())
        if not k:
            continue
        if count == n:
            return " ".join(raw[i:])
        count += k
        if count > n:
            return " ".join(words[n:])
    return ""


def ready() -> tuple[bool, str | None]:
    """The local Whisper can hear: (True, None), else (False, reason of voice.readiness)."""
    from . import voice
    return voice.readiness({**voice.settings(), "engine": "local"})


def hear(src: Path, phrase: str, language: str | None = None) -> dict:
    """Blocking. -> {heard, rest}. The burst is transcribed by the local Whisper only (VoiceError when it is not
    installed), then deleted by the caller; neither the audio nor the words are kept or logged."""
    from . import voice
    if not phrase:
        return {"heard": False, "rest": ""}
    try:                                               # a long upload is cut before Whisper, not transcribed whole
        out = voice.transcribe_file(src, language or None, engine="local", max_seconds=MAX_SECONDS + 1)
    except voice.VoiceError as e:
        if e.code == "too_long":
            return {"heard": False, "rest": ""}
        raise
    if float(out.get("duration_s") or 0) > MAX_SECONDS + 1:
        return {"heard": False, "rest": ""}
    ok, rest = match(phrase, out.get("text") or "")
    return {"heard": ok, "rest": rest if ok else ""}
