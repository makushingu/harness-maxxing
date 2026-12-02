"""The Models function of a device: the AI model servers of a computer (Ollama, LM Studio, llama.cpp, Jan, vLLM, found
by Harness Link on its 127.0.0.1 and listed in its hello), reached by the Local models page and its gateway.

No port opens on this server: an httpx transport carries each HTTP connection in a `local` stream of the device's
websocket (hub.open_stream), to that port of the computer only (the app refuses any other). A device's servers show
under a host of their own, `http://device-<id>-<port>.invalid`, mounted on the clients of local_models.py (client()).
"""
from __future__ import annotations

import asyncio
import re
from typing import Any

import httpcore
import httpx

from . import feature_on, store
from .hub import DeviceError, Offline, hub

SERVER_NAMES = {"ollama": "Ollama", "lmstudio": "LM Studio", "llamacpp": "llama.cpp", "jan": "Jan", "vllm": "vLLM"}
HOST_RE = re.compile(r"^device-(dev_[0-9a-f]{8})-(\d{1,5})\.invalid\Z")


def base_url(device_id: str, port: int) -> str:
    return f"http://device-{device_id}-{port}.invalid"


class _Stream(httpcore.AsyncNetworkStream):
    def __init__(self, s) -> None:
        self.s, self.buf = s, b""

    async def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        if not self.buf:
            try:
                data = await asyncio.wait_for(self.s.read(), timeout)
            except asyncio.TimeoutError:
                raise httpcore.ReadTimeout("the device's model server did not answer in time") from None
            if not data:
                return b""
            await self.s.consumed(len(data))
            self.buf = data
        out, self.buf = self.buf[:max_bytes], self.buf[max_bytes:]
        return out

    async def write(self, buffer: bytes, timeout: float | None = None) -> None:
        try:
            await asyncio.wait_for(self.s.write(buffer), timeout)
        except (ConnectionError, asyncio.TimeoutError) as e:
            raise httpcore.WriteError(str(e) or "the device stopped taking bytes") from None

    async def aclose(self) -> None:
        await self.s.close()

    async def start_tls(self, *a: Any, **kw: Any) -> httpcore.AsyncNetworkStream:
        raise httpcore.ConnectError("no TLS to a model server of a device")

    def get_extra_info(self, info: str) -> Any:
        return None


class _Backend(httpcore.AsyncNetworkBackend):
    def __init__(self, device_id: str, port: int) -> None:
        self.device_id, self.port = device_id, port

    async def connect_tcp(self, host: str, port: int, timeout: float | None = None, local_address: str | None = None,
                          socket_options: Any = None) -> httpcore.AsyncNetworkStream:
        try:
            s = await asyncio.wait_for(hub().open_stream(self.device_id, "local", port=self.port), timeout)
        except (Offline, DeviceError, asyncio.TimeoutError) as e:
            why = "offline" if isinstance(e, Offline) else getattr(e, "message", "") or "did not answer"
            raise httpcore.ConnectError(f"device model server: {why}") from None
        return _Stream(s)

    async def connect_unix_socket(self, *a: Any, **kw: Any) -> httpcore.AsyncNetworkStream:
        raise httpcore.ConnectError("unsupported")

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(seconds)


class DeviceTransport(httpx.AsyncHTTPTransport):
    """httpx's own transport, its connections made through the device instead of a socket. The request says
    `Host: 127.0.0.1:<port>`, as a client of the computer itself would: model servers refuse another host (Ollama:
    403, its guard against DNS rebinding)."""

    def __init__(self, device_id: str, port: int) -> None:
        super().__init__()
        self.port = port
        self._pool = httpcore.AsyncConnectionPool(network_backend=_Backend(device_id, port), max_connections=8,
                                                  keepalive_expiry=20.0)

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        request.headers["host"] = f"127.0.0.1:{self.port}"
        return await super().handle_async_request(request)


def servers(devs: list[dict] | None = None) -> list[dict]:
    """The model servers of the devices whose Models function is on (both keys), online now:
    [{device, name (the device's), server (ollama...), source, base}]."""
    if not feature_on():
        return []
    h = hub()
    out = []
    for dev in store.devices() if devs is None else devs:
        c = h.conn(dev["id"])
        if not dev.get("confirmed") or c is None or c.paused or h.function(dev, "models") != "on":
            continue
        for m in c.hello.get("models") or []:
            name = SERVER_NAMES.get(m.get("name"), str(m.get("name") or "model server"))
            out.append({"device": dev["id"], "name": dev["name"], "server": str(m.get("name") or ""),
                        "source": f"{dev['name']} · {name}", "base": base_url(dev["id"], int(m["port"]))})
    return out


def mounts(found: list[dict]) -> dict[str, httpx.AsyncBaseTransport]:
    """httpx mounts for the clients of local_models: one transport per model server of a device (servers())."""
    out: dict[str, httpx.AsyncBaseTransport] = {}
    for s in found:
        m = HOST_RE.match(s["base"].removeprefix("http://"))
        if m:
            out[s["base"]] = DeviceTransport(m.group(1), int(m.group(2)))
    return out
