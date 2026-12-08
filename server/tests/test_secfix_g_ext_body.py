"""An extension route never holds more than its cap in memory, whatever the content type of the body."""
import json

from starlette.requests import Request

from _org_helpers import client, org  # noqa: F401
from maxxing.api import extensions as api_ext


def test_a_multipart_body_over_the_cap_is_refused(client, org, monkeypatch):
    d = org.ws / "extensions" / "big"
    d.mkdir(parents=True)
    (d / "manifest.json").write_text(json.dumps({"type": "page"}))
    (d / "api.py").write_text("def handle(ctx, m, p, q, b):\n    return {'n': len(b or '')}\n")
    (d / "page.js").write_text("export function mount(){}")
    monkeypatch.setattr(api_ext, "MAX_BODY", 1000)

    async def whole_body(self):                    # read in chunks, never buffered whole before the check
        raise AssertionError("the whole body was read at once")
    monkeypatch.setattr(Request, "body", whole_body)
    ct = {"content-type": "multipart/form-data; boundary=x"}
    r = client.post("/api/ext/big/p", content=b"y" * 5000, headers=ct)
    assert r.status_code == 413 and r.json()["error"] == "too_large"
    r = client.post("/api/ext/big/p", content=b"y" * 500, headers=ct)
    assert r.status_code == 200 and r.json() == {"n": 500}
