"""The `incus` command, as the Hub uses it (system containers: one per account). Nothing else talks to Incus.

Binary: MAXXING_INCUS_BIN (tests use a fake one). Every call returns (code, stdout, stderr) or raises IncusError
through `ok()`; nothing here knows about accounts.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from typing import IO, Any


class IncusError(Exception):
    def __init__(self, message: str, code: str = "incus_error"):
        super().__init__(message)
        self.code = code


def binary() -> str:
    return os.environ.get("MAXXING_INCUS_BIN", "incus")


def installed() -> bool:
    return bool(shutil.which(binary()))


def run(args: list[str], input: str | bytes | None = None, timeout: int = 120,
        stdout: IO | None = None, stdin: IO | None = None) -> tuple[int, str, str]:
    """One incus call. `stdout`: a file that gets the output (and the errors) of a long command instead;
    `stdin`: a file fed to the command (an archive)."""
    binary_in = isinstance(input, bytes)
    try:
        r = subprocess.run([binary(), *args], input=input, timeout=timeout, text=not binary_in,
                           stdout=stdout or subprocess.PIPE, stderr=subprocess.STDOUT if stdout else subprocess.PIPE,
                           stdin=stdin if stdin is not None else (None if input is not None else subprocess.DEVNULL))
    except FileNotFoundError:
        return 127, "", "incus is not installed"
    except subprocess.TimeoutExpired:
        return 124, "", f"incus {args[0] if args else ''}: no answer after {timeout} s"
    out, err = r.stdout or "", r.stderr or ""
    if binary_in:
        out, err = (x.decode("utf-8", "replace") if isinstance(x, bytes) else x for x in (out, err))
    return r.returncode, out, err


def ok(args: list[str], **kw: Any) -> str:
    code, out, err = run(args, **kw)
    if code != 0:
        msg = (err or out).strip().splitlines()
        raise IncusError(msg[-1][:300] if msg else f"incus {' '.join(args[:2])} failed ({code})")
    return out


def version() -> str:
    code, out, _ = run(["version"], timeout=15)
    for line in out.splitlines() if code == 0 else []:
        if line.lower().startswith("client version:"):
            return line.split(":", 1)[1].strip()
    return ""


def _json(args: list[str], default: Any) -> Any:
    code, out, _ = run([*args, "--format", "json"], timeout=30)
    if code != 0:
        return default
    try:
        return json.loads(out)
    except ValueError:
        return default


def pools() -> list[dict]:
    return [p for p in _json(["storage", "list"], []) if isinstance(p, dict)]


def networks() -> list[dict]:
    return [n for n in _json(["network", "list"], []) if isinstance(n, dict)]


def instances() -> dict[str, dict]:
    """{name: {status, memory, disk, cpu_ns, processes, ip}} of every instance."""
    out = {}
    for i in _json(["list"], []):
        if not isinstance(i, dict) or not i.get("name"):
            continue
        st = i.get("state") if isinstance(i.get("state"), dict) else {}
        ip = ""
        for nic, n in ((st.get("network") or {}).items() if isinstance(st.get("network"), dict) else []):
            if nic == "lo":
                continue
            for a in n.get("addresses") or []:
                if a.get("family") == "inet" and a.get("scope") == "global":
                    ip = ip or a.get("address") or ""
        disk = ((st.get("disk") or {}).get("root") or {}) if isinstance(st.get("disk"), dict) else {}
        out[i["name"]] = {"status": str(i.get("status") or "").lower(),
                          "memory": int(((st.get("memory") or {}).get("usage")) or 0),
                          "disk": int(disk.get("usage") or 0),
                          "cpu_ns": int(((st.get("cpu") or {}).get("usage")) or 0),
                          "processes": int(st.get("processes") or 0), "ip": ip}
    return out


def exists(name: str) -> bool:
    """False only when Incus says there is no such instance: any other failure (no answer, daemon down) raises, so a
    caller never takes "Incus did not answer" for "the container is gone"."""
    code, out, err = run(["config", "get", name, "volatile.uuid"], timeout=20)
    if code == 0:
        return True
    if "not found" in (err or out).lower():
        return False
    msg = (err or out).strip().splitlines()
    raise IncusError(msg[-1][:300] if msg else f"incus config get {name} failed ({code})")


def get_config(name: str, key: str) -> str:
    """A setting of an instance ("" when unset)."""
    return ok(["config", "get", name, key], timeout=30).strip()


def launch(name: str, image: str, settings: dict[str, str]) -> None:
    args = ["launch", image, name]
    for k, v in settings.items():
        args += ["-c", f"{k}={v}"]
    ok(args, timeout=600)


def set_config(name: str, settings: dict[str, str]) -> None:
    for k, v in settings.items():
        ok(["config", "set", name, f"{k}={v}"], timeout=30)


def set_root_size(name: str, size: str) -> bool:
    """The disk quota of an instance. False when the storage pool cannot limit (a plain folder); IncusError when
    Incus failed otherwise (no answer...): the quota is then not in place, never recorded as if it were."""
    if run(["config", "device", "set", name, "root", f"size={size}"], timeout=60)[0] == 0:
        return True
    code, out, err = run(["config", "device", "override", name, "root", f"size={size}"], timeout=60)
    if code == 0:
        return True
    if code not in (124, 127) and any(p.get("driver") == "dir" for p in pools()):
        return False
    msg = (err or out).strip().splitlines()
    raise IncusError(msg[-1][:300] if msg else f"the disk limit was not set ({code})")


def set_proxy(name: str, device: str, host_port: int, inner_port: int) -> None:
    """127.0.0.1:<host_port> of the host reaches 127.0.0.1:<inner_port> inside the instance."""
    run(["config", "device", "remove", name, device], timeout=30)
    ok(["config", "device", "add", name, device, "proxy", f"listen=tcp:127.0.0.1:{host_port}",
        f"connect=tcp:127.0.0.1:{inner_port}"], timeout=30)


def device_get(name: str, device: str, key: str) -> str | None:
    """A setting of an instance's own device; None when the instance has no such device. IncusError when Incus
    could not say (no answer, not installed, another error): never taken for "no device"."""
    code, out, err = run(["config", "device", "get", name, device, key], timeout=30)
    if code == 0:
        return out.strip()
    said = (err or out).strip()
    if code not in (124, 127) and re.search(r"doesn't exist|does not exist|not found|cannot be retrieved", said, re.I):
        return None
    raise IncusError((said.splitlines() or [f"incus config device get failed ({code})"])[-1][:300])


def set_disk(name: str, device: str, source: str, path: str) -> bool:
    """A folder of the host shown inside the instance at `path`, owned inside by the same users as outside
    (`shift`: root of the container = root of the host on these files only). Plugged into a running instance at
    once. False when it was already there (nothing is unplugged then: open files stay open)."""
    if device_get(name, device, "source") == source and device_get(name, device, "path") == path:
        return False
    run(["config", "device", "remove", name, device], timeout=60)
    ok(["config", "device", "add", name, device, "disk", f"source={source}", f"path={path}", "shift=true"], timeout=60)
    return True


def remove_device(name: str, device: str) -> bool:
    if device_get(name, device, "path") is None:
        return False
    ok(["config", "device", "remove", name, device], timeout=60)
    return True


def exec_(name: str, argv: list[str], input: str | bytes | None = None, env: dict[str, str] | None = None,
          timeout: int = 120, stdout: IO | None = None, stdin: IO | None = None) -> tuple[int, str, str]:
    args = ["exec", name]
    for k, v in (env or {}).items():
        args += ["--env", f"{k}={v}"]
    return run([*args, "--", *argv], input=input, timeout=timeout, stdout=stdout, stdin=stdin)


def start(name: str) -> None:
    code, out, err = run(["start", name], timeout=120)
    if code != 0 and "already running" not in (err + out).lower():
        msg = (err or out).strip().splitlines()
        raise IncusError(msg[-1][:300] if msg else "cannot start the container")


def stop(name: str, force: bool = False) -> None:
    code, out, err = run(["stop", name, *(["--force"] if force else ["--timeout", "60"])], timeout=150)
    if code != 0 and "already stopped" not in (err + out).lower():
        if not force:
            return stop(name, force=True)
        raise IncusError((err or out).strip()[:300] or "cannot stop the container")


def delete(name: str) -> None:
    ok(["delete", name, "--force"], timeout=300)


def snapshot(name: str, snap: str) -> None:
    run(["snapshot", "delete", name, snap], timeout=120)
    ok(["snapshot", "create", name, snap], timeout=600)


def restore(name: str, snap: str) -> None:
    ok(["snapshot", "restore", name, snap], timeout=600)
