"""Read bounded resource and worktree snapshots on the local workstation."""

import math
import os
import subprocess
import time
from pathlib import Path

CPU_SAMPLE_SECONDS = 0.25


def cpu_counters(path):
    with path.open(encoding="ascii") as file:
        name, *fields = file.readline().split()
    if name != "cpu" or len(fields) < 8:
        raise ValueError("unexpected CPU counters")
    return tuple(map(int, fields[:8]))


def cpu_percent(before, after):
    delta = [new - old for old, new in zip(before, after)]
    total = sum(delta)
    if total <= 0 or any(value < 0 for value in delta):
        return None
    idle, waiting = delta[3:5]
    return {"busy_percent": round(100 * (total - idle - waiting) / total, 1),
            "io_wait_percent": round(100 * waiting / total, 1), "logical_cpus": os.cpu_count()}


def memory_usage(path):
    counters = {}
    keys = {"MemTotal", "MemAvailable", "SwapTotal", "SwapFree"}
    for line in path.read_text(encoding="ascii").splitlines():
        key, _, content = line.partition(":")
        if key in keys:
            value, unit = content.split()
            if unit != "kB" or int(value) < 0:
                raise ValueError("unexpected memory counters")
            counters[key] = int(value) * 1024
    result = {}
    for name, total_key, free_key in (("ram", "MemTotal", "MemAvailable"), ("swap", "SwapTotal", "SwapFree")):
        total, available = counters.get(total_key), counters.get(free_key)
        result[name] = {"total_bytes": total, "available_bytes": available} if (
            total is not None and available is not None and available <= total) else None
    return result


def pressure_average(path):
    for line in path.read_text(encoding="ascii").splitlines():
        category, *values = line.split()
        if category != "some":
            continue
        average = float(dict(value.split("=", 1) for value in values)["avg10"])
        return average if math.isfinite(average) and 0 <= average <= 100 else None
    return None


def disk_usage(path):
    disk = os.statvfs(path)
    unit = disk.f_frsize or disk.f_bsize
    return {"total_bytes": disk.f_blocks * unit,
            "used_bytes": (disk.f_blocks - disk.f_bfree) * unit,
            "available_bytes": disk.f_bavail * unit,
            "available_inodes": disk.f_favail if disk.f_files else None}


def parse_worktrees(output):
    rows = []
    for chunk in output.split(b"\0\0"):
        if not chunk:
            continue
        fields = {}
        for field in chunk.split(b"\0"):
            key, _, value = field.partition(b" ")
            fields[key] = value.decode("utf-8", errors="replace")
        branch = fields.get(b"branch")
        rows.append({"path": fields[b"worktree"], "branch": branch.removeprefix("refs/heads/") if branch else None,
                     "head": fields.get(b"HEAD"), "detached": b"detached" in fields,
                     "bare": b"bare" in fields, "locked": b"locked" in fields, "prunable": b"prunable" in fields})
    return rows


def worktrees(path):
    command = ["git", "-C", str(path), "worktree", "list", "--porcelain", "-z"]
    result = subprocess.run(command, capture_output=True, timeout=3, check=True,
                            env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"})
    return parse_worktrees(result.stdout)


def sample_host(disks, repositories, proc=Path("/proc")):
    def read(read_metric, path):
        try:
            return read_metric(path)
        except (OSError, ValueError, KeyError, subprocess.SubprocessError):
            return None

    before = read(cpu_counters, proc / "stat")
    if before is not None:
        time.sleep(CPU_SAMPLE_SECONDS)
    after = read(cpu_counters, proc / "stat") if before is not None else None
    memory = read(memory_usage, proc / "meminfo") or {"ram": None, "swap": None}
    pressure = {key: read(pressure_average, proc / "pressure" / key) for key in ("cpu", "memory", "io")}
    disk_rows = [{"name": name, "usage": read(disk_usage, path)} for name, path in disks]
    git_rows = [{"name": name, "worktrees": read(worktrees, path)} for name, path in repositories]
    load = read(lambda _: os.getloadavg(), proc)
    return {"cpu": cpu_percent(before, after) if after is not None else None,
            "load": load, "memory": memory, "pressure_avg10": pressure, "disks": disk_rows, "repositories": git_rows}
