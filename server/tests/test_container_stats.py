"""#283: inside an LXC / Docker container, health, Infra and the CPU top show the container's own memory, cores,
CPU, load and uptime (cgroup v2), not the host's /proc values; a host keeps the /proc values."""
from __future__ import annotations

import time

import pytest

from maxxing import cpu, health
from maxxing.infra import probe


def _cgroup(tmp_path, **files):
    for name, text in files.items():
        (tmp_path / name.replace("__", ".")).write_text(text)
    return str(tmp_path)


@pytest.fixture
def container(tmp_path, monkeypatch):
    cg = _cgroup(tmp_path, memory__max="4294967296\n", memory__current="1610612736\n",
                 memory__stat="anon 1\ninactive_file 536870912\nactive_file 2\n",
                 cpu__stat="usage_usec 1000000\nuser_usec 1\n", cpu__max="400000 100000\n", pids__current="96\n")
    monkeypatch.setattr(probe, "CGROUP", cg)
    monkeypatch.setattr(probe, "in_container", lambda: True)
    monkeypatch.setattr(health.mac, "is_mac", lambda: False)
    monkeypatch.setattr(probe.os, "sched_getaffinity", lambda _pid: set(range(8)), raising=False)
    health._load.clear()
    return tmp_path


def test_a_container_reports_its_own_memory_and_cores(container):
    total, avail = probe.container_memory()
    assert total == 4 * 1024 ** 3
    assert avail == total - (1610612736 - 536870912)             # used = current - inactive page cache, like `free`
    assert health.meminfo() == {"total": total, "avail": avail}
    assert probe.cpus() == 4                                      # 8 cores of affinity, quota of 4
    srv = probe.server()
    assert srv["cpus"] == 4 and srv["mem_total"] == total and srv["mem_available"] == avail


def test_cpu_usage_is_the_containers_share_of_its_own_cores(container, monkeypatch):
    clock = {"t": 1000.0}
    monkeypatch.setattr(health.time, "monotonic", lambda: clock["t"])
    busy, total = health._cpu_times()
    clock["t"] += 5                                               # 5 s later, 2 of the 4 cores were busy
    (container / "cpu.stat").write_text(f"usage_usec {1000000 + 10 * 1000000}\n")
    busy2, total2 = health._cpu_times()
    assert round(100 * (busy2 - busy) / (total2 - total), 1) == 50.0


def test_the_hosts_load_is_replaced_by_the_containers(container, monkeypatch):
    real_open = open

    def fake_open(path, *a, **k):
        if path == "/proc/loadavg":
            import io
            return io.StringIO("1.10 1.05 0.90 3/1990 12345\n")  # the host's: 1990 tasks, the container has 96
        return real_open(path, *a, **k)

    monkeypatch.setattr("builtins.open", fake_open)
    monkeypatch.setattr(probe, "container_uptime", lambda: 100.0)
    load = health.loadavg()
    assert load == [0.01, 0.01, 0.01]                              # 1 s of CPU over 100 s of container life
    (container / "pids.current").write_text("1900\n")             # as many tasks: lxcfs `-l`, already the container's
    assert health.loadavg() == [1.10, 1.05, 0.90]


def test_uptime_counts_from_the_containers_start(container, monkeypatch):
    monkeypatch.setattr(probe, "read", lambda path, limit=65536: "1 (systemd) S" + " 0" * 18 + " 500" + " 0" * 10
                        if path == "/proc/1/stat" else "")
    monkeypatch.setattr(probe.os, "sysconf", lambda _n: 100)
    monkeypatch.setattr(probe.time, "clock_gettime", lambda _c: 3605.0)
    assert probe.container_uptime() == pytest.approx(3600.0)      # booted 3605 s ago, PID 1 started at 5 s
    assert health.uptime_s() == pytest.approx(3600.0)


def test_a_host_keeps_the_proc_values(tmp_path, monkeypatch):
    monkeypatch.setattr(probe, "CGROUP", _cgroup(tmp_path, cpu__stat="usage_usec 5\n"))   # a root cgroup: no memory.max
    monkeypatch.setattr(probe, "in_container", lambda: False)
    assert not probe.container_cgroup()
    assert probe.container_memory() is None and probe.container_cpu_usec() is None
    assert probe.container_tasks() is None and probe.container_uptime() is None


def test_no_memory_limit_keeps_meminfo(container):
    (container / "memory.max").write_text("max\n")
    assert probe.container_memory() is None


def test_the_cpu_top_shares_over_the_containers_cores(container):
    assert cpu.probe.cpus() == 4
