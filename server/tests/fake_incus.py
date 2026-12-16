#!/usr/bin/env python3
"""A fake `incus` for the tests of maxxing/hub: instances are folders of MAXXING_FAKE_INCUS (a `state.json` each).

`exec <name> -- maxxing managed ...` really runs this checkout's `maxxing managed` with the instance's own state
folder, so a test sees what an account would store. `exec ... bash .../install.sh` succeeds unless the file
`fail-install` exists; every call is appended to `calls.log`. `incus-down`: every call but `version` fails as when
the daemon does not answer; `fail-delete`: `delete` fails; `no-network`: no managed network.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(os.environ["MAXXING_FAKE_INCUS"])
ROOT.mkdir(parents=True, exist_ok=True)
args = sys.argv[1:]
with open(ROOT / "calls.log", "a") as f:
    f.write(json.dumps(args) + "\n")


def inst(name):
    return ROOT / "instances" / name


def load(name):
    f = inst(name) / "state.json"
    if not f.exists():
        print(f"Error: Instance not found: {name}", file=sys.stderr)
        sys.exit(1)
    return json.loads(f.read_text())


def save(name, d):
    inst(name).mkdir(parents=True, exist_ok=True)
    (inst(name) / "state.json").write_text(json.dumps(d))


def main():
    cmd = args[0] if args else ""
    if cmd != "version" and (ROOT / "incus-down").exists():
        print("Error: Get \"http://unix.socket/1.0\": dial unix /var/lib/incus/unix.socket: connect: connection refused",
              file=sys.stderr)
        return 1
    if cmd == "version":
        print("Client version: 6.0.0\nServer version: 6.0.0")
    elif cmd == "storage":
        print(json.dumps([] if (ROOT / "no-pool").exists() else [{"name": "default", "driver": os.environ.get("FAKE_POOL", "btrfs")}]))
    elif cmd == "network":
        if args[1:2] == ["create"]:
            (ROOT / "no-network").unlink(missing_ok=True)
            (ROOT / "network-created").write_text(" ".join(args[2:]))
        else:
            print(json.dumps([] if (ROOT / "no-network").exists() else [{"name": "incusbr0", "managed": True}]))
    elif cmd == "profile":
        (ROOT / "profile.log").open("a").write(" ".join(args[1:]) + "\n")
    elif cmd == "admin":
        (ROOT / "preseed.yaml").write_text(sys.stdin.read())
        (ROOT / "no-pool").unlink(missing_ok=True)
    elif cmd == "list":
        out = []
        for d in sorted((ROOT / "instances").glob("*")) if (ROOT / "instances").exists() else []:
            s = json.loads((d / "state.json").read_text())
            out.append({"name": d.name, "status": s["status"],
                        "state": {"memory": {"usage": 700 * 2**20}, "cpu": {"usage": 5 * 10**9}, "processes": 42,
                                  "disk": {"root": {"usage": 3 * 2**30}},
                                  "network": {"lo": {"addresses": []},
                                              "eth0": {"addresses": [{"family": "inet", "scope": "global", "address": "10.1.2.3"}]}}}})
        print(json.dumps(out))
    elif cmd == "launch":
        image, name = args[1], args[2]
        if inst(name).exists():
            print("Error: already exists", file=sys.stderr)
            return 1
        conf = dict(a.split("=", 1) for a in args[4::2])
        save(name, {"status": "Running", "image": image, "config": conf, "devices": {}, "snapshots": {}})
    elif cmd == "config":
        if args[1] == "get":
            d = load(args[2])
            print("uuid" if args[3] == "volatile.uuid" else d["config"].get(args[3], ""))
        elif args[1] == "set":
            d = load(args[2])
            k, v = args[3].split("=", 1)
            d["config"][k] = v
            save(args[2], d)
        elif args[1] == "device":
            d = load(args[3])
            if args[2] == "get":
                if args[4] not in d["devices"] or args[5] not in d["devices"][args[4]]:
                    print("Error: Device doesn't exist", file=sys.stderr)
                    return 1
                print(d["devices"][args[4]][args[5]])
                return 0
            if args[2] == "remove":
                if args[4] not in d["devices"]:
                    return 1
                d["devices"].pop(args[4])
            elif args[2] == "add":
                d["devices"][args[4]] = {"type": args[5], **dict(a.split("=", 1) for a in args[6:])}
            elif args[2] in ("set", "override"):
                if os.environ.get("FAKE_POOL") == "dir":
                    print("Error: quota not supported", file=sys.stderr)
                    return 1
                d["devices"].setdefault(args[4], {}).update(dict(a.split("=", 1) for a in args[5:]))
            save(args[3], d)
    elif cmd == "exec":
        name = args[1]
        d = load(name)
        if d["status"] != "Running":
            print("Error: Instance is not running", file=sys.stderr)
            return 1
        argv = args[args.index("--") + 1:]
        if argv[:2] == ["maxxing", "managed"]:
            env = {k: v for k, v in os.environ.items() if not k.startswith("MAXXING_")}
            env["MAXXING_STATE"] = str(inst(name) / "state")
            env["MAXXING_WORKSPACE"] = str(inst(name) / "ws")
            r = subprocess.run([sys.executable, "-m", "maxxing", *argv[1:]], stdin=sys.stdin, env=env)
            return r.returncode
        if argv and argv[0] == "bash":
            return 1 if (ROOT / "fail-install").exists() else 0
        if argv[:2] == ["sh", "-c"] and "tar -xf" in argv[2]:
            (inst(name) / "code.tar").write_bytes(sys.stdin.buffer.read())
            return 0
        return 0
    elif cmd in ("start", "stop"):
        d = load(args[1])
        d["status"] = "Running" if cmd == "start" else "Stopped"
        save(args[1], d)
    elif cmd == "delete":
        import shutil
        load(args[1])
        if (ROOT / "fail-delete").exists():
            print("Error: Failed deleting instance: device or resource busy", file=sys.stderr)
            return 1
        shutil.rmtree(inst(args[1]))
    elif cmd == "snapshot":
        d = load(args[2])
        if args[1] == "create":
            d["snapshots"][args[3]] = {"config": dict(d["config"])}
        elif args[1] == "restore":
            d["restored"] = d.get("restored", 0) + 1
            d["status"] = "Stopped"
        elif args[1] == "delete":
            if args[3] not in d["snapshots"]:
                return 1
            d["snapshots"].pop(args[3])
        save(args[2], d)
    else:
        print(f"fake incus: unknown command {cmd}", file=sys.stderr)
        return 2
    return 0


sys.exit(main() or 0)
