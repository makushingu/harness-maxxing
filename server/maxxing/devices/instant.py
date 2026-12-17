"""Instant commands: a short spoken phrase done on a device at once, without any model (voice mode with a device).

    scroll down|up [N | a bit | a lot]  · descends / monte / remonte [un peu | beaucoup]   -> scroll (wheel notches)
    page down|up · page suivante|précédente                                              -> key pagedown / pageup
    top · bottom · tout en haut · tout en bas                                            -> key home / end
    next|previous tab · onglet suivant|précédent                                         -> key ctrl+tab / ctrl+shift+tab
    zoom in|out · zoome · dézoome                                                        -> key ctrl+plus / ctrl+minus
    go back · go forward · reload · new tab · find                                       -> key (browser shortcuts)
    retour · avance · recharge · nouvel onglet · cherche dans la page
    undo · redo · copy · paste · select all · save · enter · escape · tab
    annule · rétablis · copie · colle · tout sélectionner · enregistre · entrée · échap
    press <keys> · appuie sur <touches>                                                  -> key
    open <app> · ouvre <app>                                                             -> open_app
    type <text> · tape|écris <texte>                                                     -> type
    again · a little more · encore · encore un peu        (within REPEAT_S of a scroll)  -> the same scroll (half)

Anything else - a phrase that only looks like one of these ("open the settings and turn on dark mode", "tape une
réponse à Anna") - is None: it goes to the session as before. A match is a list of device tool calls that run through
the same checks as Claude's own (devices/tools.py: control mode, paused, the person using it, another session).
"""
from __future__ import annotations

import re
import time
import unicodedata

REPEAT_S = 15.0
NOTCHES = 5                     # a plain "scroll down"
BIT = 2
LOT = 15
MAX_NOTCHES = 40
MAX_OPEN = 60
MAX_TYPE = 500

_last: dict[tuple[str, str], tuple[float, int]] = {}      # (device, session) -> (when, dy) of the last instant scroll


def _fold(s: str) -> str:
    s = unicodedata.normalize("NFKD", s.casefold())
    return "".join(c for c in s if not unicodedata.combining(c))


# a phrase with one of these is a task for the session, never an instant command
_TASKY = re.compile(
    r"\b(and|then|into|onto|with|for|from|about|after|before|until|so|that|which|if|while"
    r"|et|puis|ensuite|avec|pour|apres|avant|jusqu|si|quand|qui|que|dans|sur)\b|[,;:!?]")
_POLITE = re.compile(r"^(?:(?:please|can you|could you|harness|hey harness|s'il te plait|stp|peux-tu|tu peux|"
                     r"est-ce que tu peux|vas-y|allez)[\s,]+)+")
_POLITE_END = re.compile(r"[\s,]+(?:please|s'il te plait|stp|merci)$")
_ARTICLE = re.compile(r"^(?:a|an|the|my|some|this|that|un|une|le|la|les|mon|ma|mes|des|du|ce|cette)\b")

_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "ten": 10,
          "un": 1, "une": 1, "deux": 2, "trois": 3, "quatre": 4, "cinq": 5, "dix": 10}
_DOWN = r"(?:scroll\s+down|go\s+down|descend[se]?|defile(?:r)?\s+vers\s+le\s+bas|plus\s+bas|vers\s+le\s+bas)"
_UP = r"(?:scroll\s+up|go\s+up|monte|remonte|monter|remonter|defile(?:r)?\s+vers\s+le\s+haut|plus\s+haut|vers\s+le\s+haut)"
_AMOUNT = (r"(?:\s+(?:by\s+|de\s+)?(?P<n>\d{1,2}|one|two|three|four|five|ten|un|une|deux|trois|quatre|cinq|dix)"
           r"(?:\s+(?:times|notches|steps|lines|fois|crans|lignes))?"
           r"|\s+(?P<bit>a\s+(?:little\s+)?bit|a\s+little|un\s+peu|un\s+petit\s+peu|legerement)"
           r"|\s+(?P<lot>a\s+lot|beaucoup|bien|encore\s+plus))?")
_SCROLL = re.compile(rf"^(?:(?P<down>{_DOWN})|(?P<up>{_UP})){_AMOUNT}$")
_REPEAT = re.compile(r"^(?:(?P<full>again|once\s+more|more|keep\s+going|encore|continue|recommence|pareil)"
                     r"|(?P<half>(?:a\s+)?(?:little|bit)\s+more|a\s+little\s+bit\s+more|encore\s+un\s+peu|"
                     r"un\s+peu\s+plus))$")
_KEY_PHRASES: dict[str, str] = {
    "pagedown": r"page\s+down|next\s+page|page\s+suivante|page\s+d'apres",
    "pageup": r"page\s+up|previous\s+page|page\s+precedente|page\s+d'avant",
    "home": r"(?:go\s+to\s+the\s+)?top(?:\s+of\s+the\s+page)?|tout\s+en\s+haut|en\s+haut\s+de\s+la\s+page",
    "end": r"(?:go\s+to\s+the\s+)?bottom(?:\s+of\s+the\s+page)?|tout\s+en\s+bas|en\s+bas\s+de\s+la\s+page",
    "next_tab": r"(?:go\s+to\s+the\s+|switch\s+to\s+the\s+)?next\s+tab|onglet\s+suivant",
    "prev_tab": r"(?:go\s+to\s+the\s+|switch\s+to\s+the\s+)?previous\s+tab|onglet\s+precedent",
    "zoom_in": r"zoom\s+in|zoome|zoomer|agrandis",
    "zoom_out": r"zoom\s+out|dezoome|dezoomer|reduis",
    "back": r"(?:go\s+)?back|retour|reviens?\s+en\s+arriere|en\s+arriere",
    "forward": r"go\s+forward|avance",
    "reload": r"reload|refresh|reload\s+the\s+page|recharge(?:\s+la\s+page)?|actualise(?:\s+la\s+page)?|rafraichis",
    "new_tab": r"(?:open\s+)?(?:a\s+)?new\s+tab|(?:ouvre\s+)?(?:un\s+)?nouvel\s+onglet",
    "find": r"find|find\s+on\s+(?:the\s+|this\s+)?page|cherche\s+dans\s+la\s+page|rechercher?\s+dans\s+la\s+page",
    "undo": r"undo|annule|annuler",
    "redo": r"redo|retablis|retablir|refais",
    "copy": r"copy|copie|copier",
    "paste": r"paste|colle|coller",
    "select_all": r"select\s+all|tout\s+selectionner|selectionne\s+tout",
    "save": r"save|enregistre|sauvegarde",
    "enter": r"(?:press\s+)?enter|(?:press\s+)?return|entree|valide|appuie\s+sur\s+entree",
    "escape": r"(?:press\s+)?escape|echap|echappe|appuie\s+sur\s+echap",
    "tab": r"(?:press\s+)?tab|tabulation",
}
_KEYS_RE = re.compile("^(?:" + "|".join(f"(?P<{k}>{v})" for k, v in _KEY_PHRASES.items()) + ")$")
_PRESS = re.compile(r"^(?:press|appuie\s+sur|tape\s+sur|touche)\s+(?P<keys>[a-z0-9+\- ]{1,40})$")
_OPEN = re.compile(r"^(?:open|launch|start|ouvre|lance|demarre)\s+(?P<name>.+)$")
_TYPE = re.compile(r"^(?:type|write|tape|ecris|saisis)\s+(?P<text>.+)$", re.S)
_KEY_WORDS = {"control": "ctrl", "controle": "ctrl", "ctrl": "ctrl", "shift": "shift", "majuscule": "shift",
              "alt": "alt", "option": "alt", "command": "cmd", "commande": "cmd", "cmd": "cmd", "windows": "cmd",
              "super": "cmd", "plus": "plus", "enter": "enter", "entree": "enter", "escape": "esc", "echap": "esc",
              "esc": "esc", "tab": "tab", "space": "space", "espace": "space", "delete": "delete",
              "supprimer": "delete", "suppr": "delete", "backspace": "backspace", "retour arriere": "backspace",
              "up": "up", "haut": "up", "down": "down", "bas": "down", "left": "left", "gauche": "left",
              "right": "right", "droite": "right", "home": "home", "end": "end", "fin": "end"}
_MODS = ("ctrl", "shift", "alt", "cmd")


def _keys(name: str, mac: bool) -> str:
    m = "cmd" if mac else "ctrl"
    return {"pagedown": "pagedown", "pageup": "pageup", "home": "home", "end": "end",
            "next_tab": "ctrl+tab", "prev_tab": "ctrl+shift+tab",
            "zoom_in": f"{m}+plus", "zoom_out": f"{m}+-",
            "back": "cmd+[" if mac else "alt+left", "forward": "cmd+]" if mac else "alt+right",
            "reload": f"{m}+r", "new_tab": f"{m}+t", "find": f"{m}+f", "undo": f"{m}+z",
            "redo": "cmd+shift+z" if mac else "ctrl+y", "copy": f"{m}+c", "paste": f"{m}+v",
            "select_all": f"{m}+a", "save": f"{m}+s", "enter": "enter", "escape": "esc", "tab": "tab"}[name]


def _chord(spoken: str) -> str | None:
    """'control shift t' / 'ctrl+t' / 'entrée' -> 'ctrl+shift+t'; None when it is not a key chord."""
    s = spoken.replace("+", " ").replace("-", " ").split()
    if not s:
        return None
    out: list[str] = []
    for w in s:
        k = _KEY_WORDS.get(w, w if (len(w) == 1 or re.fullmatch(r"f([1-9]|1[0-2])", w)) else None)
        if k is None:
            return None
        out.append(k)
    mods = [k for k in out if k in _MODS]
    rest = [k for k in out if k not in _MODS]
    if len(rest) != 1 or out[:len(mods)] != mods:
        return None
    return "+".join(mods + rest)


def _count(m: re.Match) -> int:
    if m.group("bit"):
        return BIT
    if m.group("lot"):
        return LOT
    n = m.group("n")
    if not n:
        return NOTCHES
    return max(1, min(MAX_NOTCHES, int(n) if n.isdigit() else _WORDS[n]))


def clean(text: str) -> str:
    s = _fold(text).strip().strip(".…").strip()
    s = re.sub(r"\s+", " ", s)
    s = _POLITE.sub("", s)
    return _POLITE_END.sub("", s).strip()


def match(text: str, os_name: str = "", key: tuple[str, str] = ("", ""),
          now: float | None = None) -> tuple[list[tuple[str, dict]], str] | None:
    """The device tool calls `text` asks for and a short English label of them, or None (send it to the session).
    `key` (device, session) remembers the last scroll for "again"; `os_name` "darwin" uses Command for shortcuts."""
    raw = (text or "").strip()
    if not raw or len(raw) > 200:
        return None
    s = clean(raw)
    if not s:
        return None
    now = time.time() if now is None else now
    mac = os_name == "darwin"
    # type <text>: the text as said (its own case and accents), never a task phrase
    m = _TYPE.match(s)
    if m:
        v = re.search(r"(?i)\b(?:type|write|tape|[ée]cris|saisis)\s+(.+)$", raw.strip().rstrip("."), re.S)
        said = v.group(1).strip() if v else ""
        if _ARTICLE.match(m.group("text")) or _TASKY.search(m.group("text")) or not said or len(said) > MAX_TYPE:
            return None
        if said[:1] in "\"'«“" and said[-1:] in "\"'»”" and len(said) > 2:
            said = said[1:-1].strip()
        return [("type", {"text": said})], f"typed {len(said)} characters"
    m = _KEYS_RE.match(s)
    if m:
        name = next(k for k, v in m.groupdict().items() if v)
        keys = _keys(name, mac)
        return [("key", {"keys": keys})], f"pressed {keys}"
    m = _PRESS.match(s)
    if m:
        keys = _chord(m.group("keys"))
        if keys is None:
            return None
        return [("key", {"keys": keys})], f"pressed {keys}"
    if _TASKY.search(s):
        return None
    m = _SCROLL.match(s)
    if m:
        n = _count(m) * (1 if m.group("down") else -1)
        _last[key] = (now, n)
        return [("scroll", {"dy": n})], f"scrolled {'down' if n > 0 else 'up'} {abs(n)}"
    m = _REPEAT.match(s)
    if m:
        last = _last.get(key)
        if not last or now - last[0] > REPEAT_S:
            return None
        n = last[1] if m.group("full") else (max(1, abs(last[1]) // 2) * (1 if last[1] > 0 else -1))
        _last[key] = (now, last[1])
        return [("scroll", {"dy": n})], f"scrolled {'down' if n > 0 else 'up'} {abs(n)}"
    m = _OPEN.match(s)
    if m:
        v = re.search(r"(?i)\b(?:open|launch|start|ouvre|lance|d[ée]marre)\s+(.+)$", raw.strip().rstrip("."))
        name = re.sub(r"(?i)^(?:the\s+app\s+|the\s+application\s+|l'appli(?:cation)?\s+|l'app\s+)", "", v.group(1).strip() if v else "")
        if not name or _ARTICLE.match(_fold(name)) or len(name) > MAX_OPEN or len(name.split()) > 4 or \
                not re.fullmatch(r"[\w .'&+-]+", name):
            return None
        return [("open_app", {"name": name})], f"opened {name}"
    return None
