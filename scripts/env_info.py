"""Collect the experimental environment and write Table I of the report.

  python scripts/env_info.py

Run it on the machine that ran the experiments, while the kind cluster is up.
Writes report/generated/tab_environment.tex (a LaTeX tabular that
report/main.tex includes) and prints the same values. Standard library only.

Anything that cannot be determined (tool not installed, cluster not running)
is written as "not available" so that it is visible in the report.

Environment variables
  REPORT_DIR   folder of the LaTeX report (default: <project>/report)
  RESULTS_DIR  folder with the experiment CSVs, used for the repetitions row
"""
import csv
import json
import os
import platform
import re
import subprocess
import sys
from collections import Counter
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPORT = Path(os.environ.get("REPORT_DIR", ROOT / "report"))
RESULTS = Path(os.environ.get("RESULTS_DIR", ROOT / "results"))
NA = "not available"


def run(*cmd, timeout=20):
    """stdout of a command, or None if it is missing, fails or times out."""
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return res.stdout.strip() if res.returncode == 0 and res.stdout.strip() else None


def host_os():
    system = platform.system()
    if system == "Windows":
        edition = platform.win32_edition() or ""
        edition = {"Core": "Home", "CoreSingleLanguage": "Home Single Language",
                   "Professional": "Pro"}.get(edition, edition)
        release = platform.release()
        build = platform.version().split(".")[-1]
        if release == "10" and build.isdigit() and int(build) >= 22000:
            release = "11"  # Windows 11 still reports release "10"
        return f"Windows {release} {edition} (build {build}), {platform.machine()}".replace("  ", " ")
    if system == "Darwin":
        return f"macOS {platform.mac_ver()[0]}, {platform.machine()}"
    try:
        name = platform.freedesktop_os_release().get("PRETTY_NAME", system)
    except (OSError, AttributeError):
        name = system
    return f"{name}, kernel {platform.release()}, {platform.machine()}"


def cpu_model():
    system = platform.system()
    name = None
    if system == "Windows":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                                r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
                name = winreg.QueryValueEx(key, "ProcessorNameString")[0]
        except OSError:
            pass
    elif system == "Darwin":
        name = run("sysctl", "-n", "machdep.cpu.brand_string")
    else:
        try:
            for line in Path("/proc/cpuinfo").read_text().splitlines():
                if line.lower().startswith("model name"):
                    name = line.split(":", 1)[1]
                    break
        except OSError:
            pass
    return re.sub(r"\s+", " ", name).strip() if name else (platform.processor() or NA)


def cpu_cores():
    logical = os.cpu_count()
    physical = None
    system = platform.system()
    if system == "Windows":
        out = run("powershell", "-NoProfile", "-Command",
                  "(Get-CimInstance Win32_Processor | Measure-Object NumberOfCores -Sum).Sum")
        physical = int(out) if out and out.isdigit() else None
    elif system == "Darwin":
        out = run("sysctl", "-n", "hw.physicalcpu")
        physical = int(out) if out and out.isdigit() else None
    else:
        try:
            ids = set()
            phys = core = None
            for line in Path("/proc/cpuinfo").read_text().splitlines():
                if line.startswith("physical id"):
                    phys = line.split(":")[1].strip()
                elif line.startswith("core id"):
                    core = line.split(":")[1].strip()
                    ids.add((phys, core))
            physical = len(ids) or None
        except OSError:
            pass
    if physical and logical:
        return f"{physical} cores, {logical} logical processors"
    return f"{logical} logical processors" if logical else NA


def ram_bytes():
    system = platform.system()
    try:
        if system == "Windows":
            import ctypes

            class MemoryStatus(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong),
                            ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong),
                            ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong),
                            ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

            st = MemoryStatus()
            st.dwLength = ctypes.sizeof(st)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
                return st.ullTotalPhys
            return None
        if system == "Darwin":
            out = run("sysctl", "-n", "hw.memsize")
            return int(out) if out else None
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemTotal"):
                return int(line.split()[1]) * 1024
    except (OSError, ValueError, AttributeError):
        pass
    return None


def gib(n):
    return f"{n / 2**30:.1f} GiB" if n else NA


def docker_info():
    """(engine version, resources available to Docker)."""
    version = run("docker", "version", "--format", "{{.Server.Version}}")
    if not version:
        client = run("docker", "version", "--format", "{{.Client.Version}}")
        return (f"client {client} (engine not running)" if client else NA), NA
    info = run("docker", "info", "--format", "{{.NCPU}}|{{.MemTotal}}|{{.OperatingSystem}}")
    resources = NA
    if info and info.count("|") == 2:
        ncpu, mem, opsys = info.split("|")
        mem = int(mem) if mem.isdigit() else 0
        resources = f"{ncpu} CPUs, {gib(mem)} ({opsys})"
    return version, resources


def kind_version():
    out = run("kind", "version")  # "kind v0.24.0 go1.22.6 windows/amd64"
    m = re.search(r"v\d+\.\d+\.\d+\S*", out or "")
    return m.group(0) if m else NA


def kubernetes_info():
    """(kubectl client version, server version, node summary, node software)."""
    client = server = NA
    out = run("kubectl", "version", "-o", "json")
    if out is None:  # server unreachable: kubectl exits non-zero, ask for the client only
        out = run("kubectl", "version", "--client", "-o", "json")
    if out:
        try:
            data = json.loads(out)
            client = data.get("clientVersion", {}).get("gitVersion", NA)
            server = data.get("serverVersion", {}).get("gitVersion", NA)
        except ValueError:
            pass
    nodes, software = NA, NA
    out = run("kubectl", "get", "nodes", "-o", "json")
    if out:
        try:
            items = json.loads(out)["items"]
            roles = Counter(
                "control-plane" if "node-role.kubernetes.io/control-plane"
                in n["metadata"].get("labels", {}) else "worker" for n in items)
            parts = [f"{roles[r]} {r}" for r in ("control-plane", "worker") if roles[r]]
            nodes = f"{len(items)} nodes ({' + '.join(parts)})"
            info = items[0]["status"]["nodeInfo"]
            software = f"{info.get('osImage', '?')}, {info.get('containerRuntimeVersion', '?')}"
        except (ValueError, KeyError, IndexError):
            pass
    if server == NA:
        server = "not available (cluster not running)"
    return client, server, nodes, software


def repetitions():
    """Smallest and largest number of runs per configuration found in the CSVs."""
    spec = {"selfheal.csv": ("mode", "variant"), "rolling.csv": ("variant",),
            "hpa_summary.csv": ("cpu_target",)}
    counts = []
    for name, keys in spec.items():
        path = RESULTS / name
        if not path.exists():
            continue
        try:
            with path.open(newline="") as f:
                groups = Counter(tuple(row.get(k) for k in keys) for row in csv.DictReader(f))
        except OSError:
            continue
        counts += list(groups.values())
    if not counts:
        return "no result files yet (at least 3 required)"
    lo, hi = min(counts), max(counts)
    return f"{lo} per configuration" if lo == hi else f"{lo} to {hi} per configuration"


def tex_escape(text):
    repl = {"\\": r"\textbackslash{}", "&": r"\&", "%": r"\%", "$": r"\$", "#": r"\#",
            "_": r"\_", "{": r"\{", "}": r"\}", "~": r"\textasciitilde{}",
            "^": r"\textasciicircum{}"}
    return "".join(repl.get(ch, ch) for ch in str(text))


def collect():
    docker_version, docker_resources = docker_info()
    kubectl_client, server, nodes, software = kubernetes_info()
    return [
        ("Platform", "kind (local Kubernetes in Docker), no cloud region"),
        ("Host operating system", host_os()),
        ("Host CPU", f"{cpu_model()}; {cpu_cores()}"),
        ("Host memory", gib(ram_bytes())),
        ("Docker Engine", docker_version),
        ("Docker resources", docker_resources),
        ("kind", kind_version()),
        ("Kubernetes (server)", server),
        ("kubectl (client)", kubectl_client),
        ("Cluster nodes", nodes),
        ("Node image and runtime", software),
        ("Load generator", f"Python {platform.python_version()} client (scripts/lib.py)"),
        ("Repetitions", repetitions()),
    ]


def main():
    rows = collect()
    lines = [
        "% AUTO-GENERATED by scripts/env_info.py -- do not edit, re-run the script.",
        f"% Collected on {date.today().isoformat()}.",
        r"\begin{tabular}{|l|p{0.56\columnwidth}|}",
        r"\hline",
        r"\textbf{Property} & \textbf{Value} \\",
        r"\hline",
    ]
    for key, value in rows:
        lines += [f"{tex_escape(key)} & {tex_escape(value)} \\\\", r"\hline"]
    lines += [r"\end{tabular}", ""]

    out = REPORT / "generated" / "tab_environment.tex"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines), encoding="utf-8")

    width = max(len(k) for k, _ in rows)
    for key, value in rows:
        print(f"{key:<{width}}  {value}")
    print(f"\nWritten: {out}")
    missing = [k for k, v in rows if v.startswith(NA)]
    if missing:
        print("WARNING: could not determine: " + ", ".join(missing)
              + ". Start Docker and the kind cluster and run this script again.",
              file=sys.stderr)


if __name__ == "__main__":
    main()
