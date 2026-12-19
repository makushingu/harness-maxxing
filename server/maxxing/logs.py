"""Server logging: INFO to the journal, never a secret.

httpx logs every request URL at INFO, and Telegram puts the bot token in the URL
(https://api.telegram.org/bot<token>/getUpdates) - so HTTP client logs are lowered to WARNING
and every record goes through a redaction filter as a second line of defence."""
from __future__ import annotations

import base64
import logging
import re

_NB = r"(?<![A-Za-z0-9])"     # not \b: a key right after "_" (MY_KEY_sk-...) must still match


def _basic(m: re.Match) -> str:
    """Authorization: Basic <base64 of user:password>: a base64 (padded or not) that decodes to "user:pass", or a
    long one with a digit, "+", "/" or "=" - never a plain word after "basic" ("basic auth/login failed", "basic
    src/main")."""
    tok = m.group(2)
    raw = ""
    if len(tok) % 4 != 1:                       # many clients and logs drop the "=" padding
        try:
            raw = base64.b64decode(tok + "=" * (-len(tok) % 4), validate=True).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            raw = ""
    if (":" in raw and raw.isprintable()) or (len(tok) >= 16 and re.search(r"[0-9+/=]", tok)):
        return m.group(1) + "<redacted>"
    return m.group(0)


_PATTERNS = [
    (re.compile(r"/bot\d+(?::|%3A)[A-Za-z0-9_-]+", re.I), "/bot<redacted>"),        # Telegram bot token in a URL
    (re.compile(r"bot\d{6,}(?::|%3A)[A-Za-z0-9_-]{30,}", re.I), "bot<redacted>"),
    (re.compile(_NB + r"\d{6,}(?::|%3A)AA[A-Za-z0-9_-]{30,}", re.I), "<telegram-token>"),
    (re.compile(r"(?i)(\bbearer\s+)[A-Za-z0-9._~+/=-]{16,}"), r"\1<redacted>"),      # Authorization: Bearer <token>
    (re.compile(_NB + r"(sk-ant-[a-z]+\d*-)[A-Za-z0-9_-]{16,}"), r"\1<redacted>"),   # Anthropic keys / OAuth tokens
    (re.compile(_NB + r"(gh[pousr]_|github_pat_)[A-Za-z0-9_]{20,}"), r"\1<redacted>"),  # GitHub tokens
    (re.compile(_NB + r"(gsk_|sk-)[A-Za-z0-9_-]{20,}"), r"\1<redacted>"),            # Groq / OpenAI keys
    (re.compile(_NB + r"(xai-)[A-Za-z0-9]{20,}"), r"\1<redacted>"),                   # xAI keys
    (re.compile(_NB + r"(AIza)[0-9A-Za-z_-]{35}"), r"\1<redacted>"),                  # Google API keys
    (re.compile(_NB + r"(xox[abposr]-)[A-Za-z0-9-]{10,}"), r"\1<redacted>"),          # Slack tokens
    (re.compile(_NB + r"(xapp-)[A-Za-z0-9-]{10,}"), r"\1<redacted>"),                 # Slack app tokens
    (re.compile(_NB + r"(glpat-)[A-Za-z0-9_-]{20,}"), r"\1<redacted>"),               # GitLab tokens
    (re.compile(_NB + r"(npm_)[A-Za-z0-9]{30,}"), r"\1<redacted>"),                   # npm tokens
    (re.compile(_NB + r"((?:AKIA|ASIA)[0-9A-Z]{4})[0-9A-Z]{12}(?![0-9A-Z])"), r"\1<redacted>"),  # AWS access keys
    (re.compile(_NB + r"([sr]k_(?:live|test)_)[A-Za-z0-9]{16,}"), r"\1<redacted>"),    # Stripe keys
    (re.compile(_NB + r"(hf_)[A-Za-z0-9]{30,}"), r"\1<redacted>"),                     # Hugging Face tokens
    # JSON Web Tokens; "_" and "-" are in the token's alphabet: with _NB every "-eyJ" of a long run rescans to its end
    (re.compile(r"(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]+"), "<jwt>"),
    (re.compile(r"(?i)(\bbasic\s+)([A-Za-z0-9+/]{8,}={0,2})"), _basic),                        # Basic auth
    # user:pass@ (or :pass@, REDIS_URL) in a URL; the scheme is bounded: an unbounded one rescans the whole run from
    # every "a." or "a-" in it; the password runs to the last "@" before the path (p@ss@host)
    (re.compile(r"(?i)(\b[a-z][a-z0-9+.-]{0,63}://[^\s:/@'\"]*:)[^\s/'\"]+(@)"), r"\1<redacted>\2"),
    # "password": "..." / password=... / DB_PASSWORD=... / PGPASSWORD=... / MYSQL_PWD=... (not PWD=, the cwd); never "password: <word>" (prose: "password: reset link sent").
    # A quoted value runs to its closing quote ("a b", "ab\"cd"); \" is JSON escaped twice ({\"password\": \"x\"})
    (re.compile(r"""(?i)(\\?["']?(?<![A-Za-z0-9])(?:(?:pg)?(?:password|passwd)|mysql_pwd|client_secret)\\?["']?\s*(?:=\s*|:\s*(?=\\?["'])))"""
                r"""(?:(\\["'])[^"'\\\s]+|(["'])(?:\\.|(?!\3)[^\\\n])+|[^"'\s&,}]+)"""),
     lambda m: m.group(1) + (m.group(2) or m.group(3) or "") + "<redacted>"),
    # a token in a URL's query string (?access_token=, &api_key=) and the API key headers
    (re.compile(r"(?i)([?&](?:access_token|refresh_token|id_token|token|api(?:[_-]|%5f)?key|key|secret|client_secret)=)"
                r"(?!<redacted>|\[hidden\])[^&\s#\"']+"), r"\1<redacted>"),
    (re.compile(r"(?i)(\bauthorization[\"']?\s*[:=]\s*[\"']?token\s+)[A-Za-z0-9._~+/=-]{16,}"), r"\1<redacted>"),
    (re.compile(r"(?i)(\bx-api-key[\"']?\s*[:=]\s*[\"']?)[A-Za-z0-9._~+/=-]{16,}"), r"\1<redacted>"),
    # a key without a known prefix after a generic name: {"api_key": "..."}, X-Goog-Api-Key: ..., OPENAI_API_KEY=...;
    # the value needs 16+ characters ("the token expired", "api key: missing" stay)
    (re.compile(r"""(?i)((?<![A-Za-z0-9])(?:api[_-]?key|access[_-]?token|token|secret[_-]?key|secret)\\?["']?\s*[:=]\s*"""
                r"""\\?["']?)[A-Za-z0-9._~+/=-]{16,}"""), r"\1<redacted>"),
]


def redact(text: str) -> str:
    for rx, repl in _PATTERNS:
        text = rx.sub(repl, text)
    return text


class RedactSecrets(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:  # noqa: BLE001 - a malformed call (wrong number of args): logging would print the raw args
            msg = None
            record.msg, record.args = redact(f"{record.msg} {record.args!r}"), None
        if msg is not None:
            clean = redact(msg)
            if clean != msg:
                record.msg, record.args = clean, None
        if record.exc_info and not record.exc_text:     # the handler formats the traceback later, unfiltered
            try:
                record.exc_text = logging.Formatter().formatException(record.exc_info)
            except Exception:  # noqa: BLE001
                pass
        if record.exc_text:
            record.exc_text = redact(record.exc_text)
        if record.stack_info:
            record.stack_info = redact(record.stack_info)
        return True


def setup(level: int = logging.INFO) -> None:
    logging.basicConfig(level=level, format="%(levelname)s %(name)s: %(message)s")
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
    f = RedactSecrets()
    # uvicorn's loggers have their own handlers, no propagation to the root: a logger filter survives its dictConfig
    uvicorn = [logging.getLogger(n) for n in ("uvicorn", "uvicorn.error", "uvicorn.access")]
    for target in [*logging.getLogger().handlers, *uvicorn]:
        if not any(isinstance(x, RedactSecrets) for x in target.filters):
            target.addFilter(f)
