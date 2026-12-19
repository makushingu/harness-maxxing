import logging

from maxxing import logs


def test_redact_known_secret_formats():
    url = "POST https://api.telegram.org/bot123456789:AAFakeTokenForTestsOnly0123456789abcd/getUpdates"
    assert logs.redact(url) == "POST https://api.telegram.org/bot<redacted>/getUpdates"
    assert "AAFake" not in logs.redact("token 123456789:AAFakeTokenForTestsOnly0123456789abcd here")
    assert logs.redact("key sk-ant-oat01-abcdefghijklmnopqrstuvwxyz") == "key sk-ant-oat01-<redacted>"
    assert logs.redact("ghp_" + "a" * 36) == "ghp_<redacted>"
    assert logs.redact("nothing secret: 12:30, /api/sessions") == "nothing secret: 12:30, /api/sessions"


def test_setup_quiets_httpx_and_filters_records(caplog):
    logs.setup()
    assert logging.getLogger("httpx").getEffectiveLevel() >= logging.WARNING
    rec = logging.LogRecord("x", logging.INFO, __file__, 1, "call %s", ("https://api.telegram.org/bot1234567:AAabcdefghijklmnopqrstuvwxyz0123456789/x",), None)
    logs.RedactSecrets().filter(rec)
    assert rec.getMessage() == "call https://api.telegram.org/bot<redacted>/x"


def test_tracebacks_and_uvicorn_records_are_redacted():
    import io
    import logging.config
    token = "123456789:AA" + "b" * 33
    logs.setup()
    root_filter = next(x for x in logging.getLogger().handlers[0].filters if isinstance(x, logs.RedactSecrets))
    out = io.StringIO()
    h = logging.StreamHandler(out)
    h.addFilter(root_filter)
    lg = logging.getLogger("maxxing.test_logs_tb")
    lg.addHandler(h)
    lg.propagate = False
    try:
        try:
            raise RuntimeError(f"call https://api.telegram.org/bot{token}/getMe failed ({token})")
        except RuntimeError:
            lg.exception("boom")
        lg.error("stack", stack_info=True)
    finally:
        lg.removeHandler(h)
    assert "RuntimeError" in out.getvalue() and token not in out.getvalue()
    # uvicorn installs its own handlers (dictConfig, no propagation): the filter sits on its loggers
    logging.config.dictConfig({"version": 1, "disable_existing_loggers": False,
                               "handlers": {"s": {"class": "logging.StreamHandler", "stream": "ext://sys.stderr"}},
                               "loggers": {"uvicorn.error": {"handlers": ["s"], "propagate": False}}})
    uv = logging.getLogger("uvicorn.error")
    try:
        rec = uv.makeRecord("uvicorn.error", logging.ERROR, __file__, 1, "token %s", (token,), None)
        assert uv.filter(rec)
        assert token not in rec.getMessage()
    finally:
        uv.handlers.clear()
        uv.propagate = True


def test_malformed_call_does_not_print_the_raw_args(capsys):
    import io
    token = "sk-ant-oat01-" + "Q" * 40
    out = io.StringIO()
    h = logging.StreamHandler(out)
    h.addFilter(logs.RedactSecrets())
    lg = logging.getLogger("maxxing.test_logs_malformed")
    lg.addHandler(h)
    lg.propagate = False
    try:
        lg.warning("bad %s %s", token)          # one argument missing
    finally:
        lg.removeHandler(h)
    err = capsys.readouterr().err
    assert "Q" * 20 not in out.getvalue() and "Q" * 20 not in err
    assert "bad %s %s" in out.getvalue() and "sk-ant-oat01-<redacted>" in out.getvalue()


def test_redact_more_formats():
    secret = "Z" * 40
    for raw in (f"Authorization: Bearer {secret}", f"{{'authorization': 'Bearer {secret}'}}",
                f"xai-{secret}", f"AIza{secret[:35]}", f"/bot123456789%3AAA{secret}/getMe",
                f"url bot123456789:AA{secret}", f"MY_KEY_sk-{secret}", f"x_ghp_{secret}"):
        assert secret[:20] not in logs.redact(raw), raw
    assert logs.redact("task-" + "a" * 30) == "task-" + "a" * 30      # a word ending in "sk-" is not a key


def test_redact_common_credential_formats():
    cases = {
        "slack " + "xox" + "b-1234567890-abcdefghijKLMN": "abcdefghijKLMN",
        "aws " + "AKIA" + "IOSFODNN7EXAMPLE": "ODNN7EXAMPLE",
        "jwt eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.c2lnbmF0dXJl": "c2lnbmF0dXJl",
        "Authorization: Basic dTpzM2NyM3QtVmFsdWVfMDEyMzQ1Njc4OQ==": "dTpzM2NyM3Qt",
        "db postgresql://admin:S3cretPassw0rd@db:5432/x": "S3cretPassw0rd",
        '{"password": "hunter2-Value"}': "hunter2-Value",
        "login?user=a&password=hunter2-Value&x=1": "hunter2-Value",
        "stripe sk" + "_live_" + "a1" * 12: "a1" * 12,
        "stripe rk" + "_live_" + "b2" * 12: "b2" * 12,
        "hf hf" + "_" + "c3" * 17: "c3" * 17,
    }
    for raw, secret in cases.items():
        assert secret not in logs.redact(raw), raw
    for plain in ("Basic configuration works", "https://example.com:8443/path", "http://user@host/x",
                  "the password is required", "12:30 at host:8080"):
        assert logs.redact(plain) == plain, plain


def test_url_credentials_pattern_stays_linear_on_long_dotted_runs():
    import time
    for unit in ("a.", "a-", "a+", "a1."):
        text = unit * (100_000 // len(unit))     # unbounded scheme: minutes; bounded: milliseconds
        t = time.perf_counter()
        assert logs.redact(text) == text
        assert time.perf_counter() - t < 2, unit
    long_run = "x." * 5000 + "postgres://admin:S3cretPassw0rd@db/x"
    assert "S3cretPassw0rd" not in logs.redact(long_run)
    assert "S3cretPassw0rd" not in logs.redact("db mongodb+srv://admin:S3cretPassw0rd@db/x")


def test_jwt_pattern_stays_linear_on_long_dash_runs():
    import time
    for unit in ("-eyJ", "_eyJ", "-eyJa.eyJ"):
        text = unit * (200_000 // len(unit))     # a JWT search from every "eyJ" of the run: tens of seconds
        t = time.perf_counter()
        assert logs.redact(text) == text
        assert time.perf_counter() - t < 1, unit
    jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.c2lnbmF0dXJl"
    assert logs.redact(f"MY_JWT={jwt}") == "MY_JWT=<jwt>"
    assert logs.redact(f"Authorization: Bearer {jwt}") == "Authorization: Bearer <redacted>"


def test_basic_and_password_rules_leave_plain_text_alone():
    for plain in ("basic auth/login failed", "using basic python3 tools", "Basic2 tier", "basic src/main",
                  "password: reset link sent to user", "ask for a password, then retry", "Password: required"):
        assert logs.redact(plain) == plain, plain
    assert logs.redact("Authorization: Basic dXNlcjpwYXNz") == "Authorization: Basic <redacted>"
    assert logs.redact("authorization: basic dTpzM2NyM3QtVmFsdWVfMDEyMzQ1Njc4OQ==") == "authorization: basic <redacted>"
    assert logs.redact('password="x"') == 'password="<redacted>"'
    assert logs.redact("password=secret") == "password=<redacted>"
    assert logs.redact("{'password': 'hunter2'}") == "{'password': '<redacted>'}"
    assert logs.redact('"client_secret":"abc123"') == '"client_secret":"<redacted>"'


def test_basic_unpadded_base64_is_redacted():
    # base64 without its "=" padding (user:passw0rd1): many clients and logs drop it
    assert logs.redact("Authorization: Basic dXNlcjpwYXNzdzByZDE") == "Authorization: Basic <redacted>"
    assert logs.redact("Authorization: Basic dXNlcjpzM2NyM3QtcGFzcw") == "Authorization: Basic <redacted>"


def test_password_names_with_a_prefix_are_redacted():
    # env dumps and docker compose config: the name ends in _PASSWORD / _CLIENT_SECRET
    for raw in ("DB_PASSWORD=fake-Value-123", "POSTGRES_PASSWORD=fake-Value-123", '{"db_password": "fake-Value-123"}',
                "OAUTH_CLIENT_SECRET=fake-Value-123", "MYSQL_ROOT_PASSWD=fake-Value-123"):
        assert "fake-Value-123" not in logs.redact(raw), raw
    assert logs.redact("DB_PASSWORD=x") == "DB_PASSWORD=<redacted>"
    for plain in ("PASSWORD_FILE=/run/secrets/db", "mypassword=reset", "db_password: required"):
        assert logs.redact(plain) == plain, plain


def test_url_password_without_a_user_is_redacted():
    assert logs.redact("REDIS_URL=redis://:fake-Pass-123@redis:6379/0") == "REDIS_URL=redis://:<redacted>@redis:6379/0"
    for plain in ("http://:8080/x", "see https://host:8443/a@b", "ws://:9000"):
        assert logs.redact(plain) == plain, plain


def test_url_password_holding_an_at_sign_is_redacted():
    assert logs.redact("postgres://u:p@ss-fake-Pass@db/x") == "postgres://u:<redacted>@db/x"
    assert logs.redact("postgres://u:fake@db/x mail me@example.com") == "postgres://u:<redacted>@db/x mail me@example.com"
    import time
    for text in ("a://:" + "@" * 200_000, "a://:" + "x" * 200_000, "a://u:x@" * 50_000):
        t = time.perf_counter()
        logs.redact(text)
        assert time.perf_counter() - t < 2


def test_tokens_in_query_strings_and_api_key_headers_are_redacted():
    secret = "fake-Token-0123456789"
    for raw in (f"GET /x?access_token={secret} HTTP/1.1", f"https://h/api?token={secret}#top",
                f"https://h/api?a=1&api_key={secret}&b=2", f"https://h/v1?key={secret}",
                f"Authorization: Token {secret}", f"X-Api-Key: {secret}", f'{{"x-api-key": "{secret}"}}'):
        assert secret not in logs.redact(raw), raw
    assert logs.redact(f"https://h/api?a=1&api_key={secret}&b=2") == "https://h/api?a=1&api_key=<redacted>&b=2"
    for plain in ("https://h/search?q=token&page=2", "the token expired", "api key: missing", "?monkey=1",
                  "GET /x?key=[hidden]&v=1", "GET /x?key=<redacted>"):
        assert logs.redact(plain) == plain, plain


def test_quoted_and_escaped_passwords_are_redacted_in_full():
    import json
    assert logs.redact('password="fake secret value"') == 'password="<redacted>"'
    assert logs.redact('{"password":"ab\\"fake-Pass-123", "user": "bob"}') == '{"password":"<redacted>", "user": "bob"}'
    twice = json.dumps(json.dumps({"password": "fake-Pass-123", "user": "bob"}))
    assert "fake-Pass-123" not in logs.redact(twice) and "bob" in logs.redact(twice)
    assert logs.redact(twice) == twice.replace("fake-Pass-123", "<redacted>")
    assert logs.redact("{'password': 'it is fake'}") == "{'password': '<redacted>'}"


def test_postgres_and_mysql_password_variables_are_redacted():
    for raw in ("PGPASSWORD=hunter2secret psql -h db", "MYSQL_PWD=hunter2secret mysql -h db",
                '{"PGPASSWORD": "hunter2secret"}', "export MYSQL_PWD='hunter2secret'"):
        assert "hunter2" not in logs.redact(raw), raw
    for plain in ("PWD=/root/dev", "OLDPWD=/tmp", "mypassword=reset"):
        assert logs.redact(plain) == plain, plain


def test_generic_key_names_and_more_token_prefixes_are_redacted():
    secret = "a8f3c9d1e2b4f6a7c8d9"
    for raw in (f'{{"api_key": "{secret}"}}', f'"token":"{secret}"', f'{{"secret": "{secret}"}}',
                f"X-Goog-Api-Key: {secret}", f"OPENAI_API_KEY={secret}", f"GET /x?api%5Fkey={secret}",
                f'{{\\"access_token\\": \\"{secret}\\"}}', f"glpat-{secret}", f"npm_{secret}{secret}",
                f"xapp-1-A0123-{secret}"):
        assert secret not in logs.redact(raw), raw
    assert logs.redact(f'{{"api_key": "{secret}"}}') == '{"api_key": "<redacted>"}'
    for plain in ("the token expired", "api key: missing", "token: short", '{"token_count": 1234567890123456789}',
                  "mytoken=a8f3c9d1e2b4f6a7c8d9", "secret: none"):
        assert logs.redact(plain) == plain, plain
