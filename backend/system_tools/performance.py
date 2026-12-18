"""System performance telemetry tool using psutil (CPU, RAM, disk, battery, top processes)."""

from __future__ import annotations

import os
from typing import Any

import psutil

from backend.system_tools.contracts import make_result


def _collect_top_processes(sort_by: str = "memory", limit: int = 5) -> list[dict[str, Any]]:
    procs: list[dict[str, Any]] = []
    for proc in psutil.process_iter(["pid", "name", "cpu_percent", "memory_info"]):
        try:
            info = proc.info
            pid = int(info.get("pid") or 0)
            if pid == 0:
                continue
            mem_info = info.get("memory_info")
            mem_mb = round((mem_info.rss / (1024 * 1024)), 1) if mem_info else 0.0
            cpu_pct = round(float(info.get("cpu_percent") or 0.0), 1)
            procs.append({
                "pid": pid,
                "name": info.get("name") or "unknown",
                "memory_mb": mem_mb,
                "cpu_percent": cpu_pct,
            })
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue

    key_name = "cpu_percent" if sort_by == "cpu" else "memory_mb"
    procs.sort(key=lambda p: p[key_name], reverse=True)
    return procs[:limit]


def get_performance_status(metric: str = "summary") -> dict[str, Any]:
    """Query CPU, RAM, disk, battery, or top processes via psutil."""
    kind = metric.strip().lower()
    valid_metrics = {
        "summary",
        "cpu",
        "ram",
        "memory",
        "disk",
        "battery",
        "processes",
        "battery_ram",
        "cpu_ram",
        "battery_cpu",
    }
    if kind not in valid_metrics:
        return make_result(
            "error",
            "performance",
            f"Unsupported performance metric '{metric}'.",
            {"supported_metrics": sorted(valid_metrics)},
        )

    try:
        needs_cpu_sample = kind in ("summary", "cpu", "cpu_ram", "battery_cpu")
        cpu_pct = round(float(psutil.cpu_percent(interval=0.15 if needs_cpu_sample else None)), 1)
        vm = psutil.virtual_memory()
        ram_pct = round(float(vm.percent), 1)
        ram_used_gb = round(vm.used / (1024 ** 3), 1)
        ram_total_gb = round(vm.total / (1024 ** 3), 1)

        system_drive = os.getenv("SystemDrive", "C:") + "\\"
        disk = psutil.disk_usage(system_drive)
        disk_free_gb = round(disk.free / (1024 ** 3), 1)
        disk_total_gb = round(disk.total / (1024 ** 3), 1)
        disk_pct = round(float(disk.percent), 1)

        batt = psutil.sensors_battery()
        battery_data = (
            {
                "percent": round(float(batt.percent), 1),
                "power_plugged": bool(batt.power_plugged),
            }
            if batt is not None
            else None
        )

        data: dict[str, Any] = {
            "cpu_percent": cpu_pct,
            "ram_percent": ram_pct,
            "ram_used_gb": ram_used_gb,
            "ram_total_gb": ram_total_gb,
            "disk_drive": system_drive,
            "disk_percent": disk_pct,
            "disk_free_gb": disk_free_gb,
            "disk_total_gb": disk_total_gb,
            "battery": battery_data,
        }

        if kind == "cpu":
            msg = f"CPU usage is {cpu_pct} percent, sir."
        elif kind in ("ram", "memory"):
            msg = f"Memory usage is {ram_pct} percent, using {ram_used_gb} of {ram_total_gb} gigabytes, sir."
        elif kind == "disk":
            msg = f"Drive {system_drive[0]} has {disk_free_gb} gigabytes free out of {disk_total_gb}, at {disk_pct} percent used, sir."
        elif kind == "battery":
            if battery_data is None:
                msg = "No system battery was detected, sir."
            else:
                plug = "plugged in" if battery_data["power_plugged"] else "on battery"
                msg = f"Battery is at {battery_data['percent']} percent and {plug}, sir."
        elif kind == "battery_ram":
            if battery_data is None:
                batt_part = "No system battery was detected"
            else:
                plug = "plugged in" if battery_data["power_plugged"] else "on battery"
                batt_part = f"Battery is at {battery_data['percent']} percent and {plug}"
            msg = (
                f"{batt_part}, and RAM usage is at {ram_pct} percent "
                f"({ram_used_gb} of {ram_total_gb} gigabytes), sir."
            )
        elif kind == "cpu_ram":
            msg = (
                f"CPU usage is {cpu_pct} percent, and RAM usage is {ram_pct} percent "
                f"({ram_used_gb} of {ram_total_gb} gigabytes), sir."
            )
        elif kind == "battery_cpu":
            if battery_data is None:
                batt_part = "No system battery was detected"
            else:
                plug = "plugged in" if battery_data["power_plugged"] else "on battery"
                batt_part = f"Battery is at {battery_data['percent']} percent and {plug}"
            msg = f"{batt_part}, and CPU usage is {cpu_pct} percent, sir."
        elif kind == "processes":
            top_procs = _collect_top_processes(sort_by="memory", limit=5)
            data["top_processes"] = top_procs
            top_desc = ", ".join(f"{p['name']} at {p['memory_mb']} megabytes" for p in top_procs[:3])
            msg = f"Top memory processes are {top_desc}, sir." if top_desc else "No active processes could be enumerated, sir."
        else:
            top_procs = _collect_top_processes(sort_by="memory", limit=3)
            data["top_processes"] = top_procs
            batt_note = (
                f" Battery is at {battery_data['percent']} percent."
                if battery_data is not None
                else ""
            )
            msg = (
                f"CPU is at {cpu_pct} percent, memory at {ram_pct} percent "
                f"({ram_used_gb} of {ram_total_gb} gigabytes), and drive {system_drive[0]} "
                f"has {disk_free_gb} gigabytes free.{batt_note} Everything is nominal, sir."
            )

        return make_result("ok", f"performance_{kind}", msg, data)
    except Exception as exc:
        return make_result(
            "error",
            f"performance_{kind}",
            f"Failed to read system performance metrics: {exc}",
            {"exception": type(exc).__name__},
        )
