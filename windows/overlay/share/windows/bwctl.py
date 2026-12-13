"""BunkerWeb for Windows: control helper (bwctl).

    bwctl status             service states, nginx health, the internal API and Microsoft Defender (exclusions, detections)
    bwctl defender           Microsoft Defender report: missing exclusions and what it detected under C:\bunkerweb (exit 1 if any)
    bwctl reload             ask nginx (internal API, API_HTTP_PORT) to reload its current configuration
    bwctl reload-scheduler   ask the scheduler to re-read variables.env and regenerate the config
    bwctl restart [svc ...]  restart services (default: all installed ones, in dependency order)
    bwctl firewall           (re)create the Windows Firewall rule for HTTP_PORT/HTTPS_PORT from variables.env
    bwctl test               run `nginx -t` against the live configuration
    bwctl logs [name] [-n N] print the tail of a log file (error, access, scheduler, ui, api, service-<name>)
"""

import ctypes
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
from ctypes import wintypes
from pathlib import Path

ROOT_DIR = r"C:\bunkerweb"
ETC = Path(ROOT_DIR) / "etc" / "bunkerweb"
LOG_DIR = Path(ROOT_DIR) / "var" / "log" / "bunkerweb"
NGINX_EXE = ROOT_DIR + r"\usr\sbin\nginx.exe"
RELOAD_MARKER = Path(ROOT_DIR) / "var" / "tmp" / "bunkerweb" / "reloading"
SERVICES = ("bunkerweb-nginx", "bunkerweb-scheduler", "bunkerweb-ui", "bunkerweb-api")
SCHEDULER_RELOAD_EVENT = "Global\\bunkerweb_scheduler_reload"
# The Microsoft Defender exclusions of the installer's "defender" task (DefenderExclusions in windows/installer/bunkerweb.iss;
# windows/build/test-port.py keeps both lists equal)
DEFENDER_EXCLUSIONS = (
    r"C:\bunkerweb\usr\sbin",
    r"C:\bunkerweb\usr\bin",
    r"C:\bunkerweb\usr\share\bunkerweb\service",
    r"C:\bunkerweb\usr\share\bunkerweb\deps\lib",
    r"C:\bunkerweb\usr\share\bunkerweb\core\modsecurity",
    r"C:\bunkerweb\var\cache\bunkerweb\modsecurity",
    r"C:\bunkerweb\var\cache\bunkerweb\bunkernet",
)
DEFENDER_DAYS = 30  # detections older than this are not reported

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32.OpenEventW.restype = wintypes.HANDLE
kernel32.OpenEventW.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR)
kernel32.SetEvent.argtypes = (wintypes.HANDLE,)
kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)


def parse_env_file(path: Path) -> dict:
    values = {}
    if not path.is_file():
        return values
    for line in path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        if not line.strip() or line.lstrip().startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value
    return values


def variables() -> dict:
    return parse_env_file(ETC / "variables.env")


def service_state(name: str) -> str:
    proc = subprocess.run(["sc.exe", "query", name], capture_output=True, text=True)
    if proc.returncode != 0:
        return "not installed"
    for line in proc.stdout.splitlines():
        if "STATE" in line:
            return line.split()[-1].lower()
    return "unknown"


def http(url: str, method: str = "GET", host: str = None, token: str = None, timeout: int = 10):
    headers = {}
    if host:
        headers["Host"] = host
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, method=method, headers=headers, data=b"" if method == "POST" else None)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")
    except Exception as e:  # connection refused, timeout ...
        return 0, str(e)


def port_setting(v: dict, key: str, default: str) -> str:
    value = v.get(key, "").strip() or default
    if not value.isdigit() or not 0 < int(value) < 65536:
        raise ValueError(f"{key}={value!r} in variables.env is not a valid TCP port")
    return value


def cmd_status(_args) -> int:
    v = variables()
    for name in SERVICES:
        print(f"{name:<22} {service_state(name)}")
    health_port = v.get("HEALTHCHECK_PORT", "").strip() or "6000"
    code, body = http(f"http://127.0.0.1:{health_port}/healthz", host="healthcheck.bunkerweb.io", timeout=3)
    print(f"{'nginx health':<22} {body.strip() if code == 200 else f'unreachable ({body.strip()[:80]})'}")
    api_ip = v.get("API_LISTEN_IP", "127.0.0.1").strip() or "127.0.0.1"
    api_port = v.get("API_HTTP_PORT", "5000").strip() or "5000"
    code, body = http(f"http://{api_ip}:{api_port}/ping", host=v.get("API_SERVER_NAME", "bwapi").strip() or "bwapi", token=v.get("API_TOKEN", "").strip(), timeout=3)
    print(f"{'internal api':<22} {'ok' if code == 200 else f'{code} {body.strip()[:80]}'}")
    if "IS_LOADING" in v and v["IS_LOADING"].strip().lower() == "yes":
        print("\nNOTE: IS_LOADING=yes is set in C:\\bunkerweb\\etc\\bunkerweb\\variables.env - BunkerWeb serves the loading page until you remove it.")
    lines, _problems = defender_report()
    for line in lines:
        print(line)
    return 0


# Microsoft Defender has quarantined files of this port (nginx.exe, CRS data files, the BunkerNet report cache) days or weeks after the
# installation, after a signature update or a cloud verdict. Nothing in BunkerWeb notices that until a service fails to start, so this
# reads Defender's own records: the exclusions the installer set up, and every detection of a file under C:\bunkerweb.
def _as_list(value) -> list:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def defender_query():
    """Defender's state as a dict, or a string saying why it could not be read."""
    script = (
        "$ErrorActionPreference = 'Stop'; [Console]::OutputEncoding = [Text.Encoding]::UTF8; "
        "if (-not (Get-Command Get-MpPreference -ErrorAction SilentlyContinue)) { exit 3 }; "
        "$status = Get-MpComputerStatus; $pref = Get-MpPreference; "
        "$names = @{}; Get-MpThreat -ErrorAction SilentlyContinue | ForEach-Object { $names[[string]$_.ThreatID] = $_.ThreatName }; "
        f"$since = (Get-Date).AddDays(-{DEFENDER_DAYS}); "
        "$detections = @(Get-MpThreatDetection -ErrorAction SilentlyContinue | "
        "Where-Object { $_.InitialDetectionTime -ge $since -and ((@($_.Resources) -join ' ') -like '*\\bunkerweb\\*') } | "
        "ForEach-Object { @{ time = $_.InitialDetectionTime.ToString('yyyy-MM-dd HH:mm:ss'); name = $names[[string]$_.ThreatID]; "
        "id = [string]$_.ThreatID; resources = @($_.Resources); success = [bool]$_.ActionSuccess } }); "
        "@{ realtime = [bool]$status.RealTimeProtectionEnabled; signatures = [string]$status.AntivirusSignatureVersion; "
        "exclusions = @($pref.ExclusionPath); detections = $detections } | ConvertTo-Json -Depth 5 -Compress"
    )
    try:
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"could not be queried ({e})"
    if proc.returncode == 3:
        return "not available (no Defender PowerShell cmdlets, another antivirus product may be active)"
    if proc.returncode != 0:
        return f"could not be queried ({(proc.stderr or proc.stdout).strip()[:200]})"
    try:
        data = json.loads(proc.stdout)
    except ValueError:
        return f"could not be queried (unexpected output: {proc.stdout.strip()[:200]})"
    return data if isinstance(data, dict) else f"could not be queried (unexpected output: {proc.stdout.strip()[:200]})"


def defender_report() -> tuple:
    """(lines to print, number of problems): missing exclusions and recent detections under C:\\bunkerweb."""
    data = defender_query()
    if isinstance(data, str):
        return [f"{'microsoft defender':<22} {data}"], 0
    lines = [f"{'microsoft defender':<22} real-time protection {'on' if data.get('realtime') else 'off'}, signatures {data.get('signatures') or '?'}"]
    problems = 0
    exclusions = [str(e) for e in _as_list(data.get("exclusions"))]
    elevated = not any(e.startswith("N/A") for e in exclusions)
    if not elevated:
        lines.append(f"{'  exclusions':<22} cannot be read without administrator rights (run from an elevated shell)")
    else:
        have = {e.rstrip("\\").lower() for e in exclusions}
        missing = [e for e in DEFENDER_EXCLUSIONS if e.lower() not in have]
        if missing:
            problems += len(missing)
            lines.append(f"{'  exclusions':<22} {len(missing)} of {len(DEFENDER_EXCLUSIONS)} missing (installer task 'defender', README 5.1):")
            lines += [f"{'':<24}{e}" for e in missing]
        else:
            lines.append(f"{'  exclusions':<22} all {len(DEFENDER_EXCLUSIONS)} in place")
    # one line per threat and file, newest first (the BunkerNet cache was hit every hour: 30 identical lines say less than one with a count)
    grouped = {}
    for detection in _as_list(data.get("detections")):
        name = detection.get("name") or f"threat {detection.get('id')}"
        for resource in _as_list(detection.get("resources")):
            resource = str(resource)
            if not resource.startswith("file:_") or "\\bunkerweb\\" not in resource.lower():
                continue
            entry = grouped.setdefault((name, resource[len("file:_"):]), {"count": 0, "last": "", "success": True})
            entry["count"] += 1
            entry["last"] = max(entry["last"], str(detection.get("time") or ""))
            entry["success"] = entry["success"] and bool(detection.get("success"))
    if grouped:
        problems += len(grouped)
        lines.append(f"{'  detections':<22} {len(grouped)} file(s) under C:\\bunkerweb in the last {DEFENDER_DAYS} days:")
        for (name, path), entry in sorted(grouped.items(), key=lambda item: item[1]["last"], reverse=True):
            action = "removed/quarantined" if entry["success"] else "action failed"
            lines.append(f"{'':<24}{entry['last']}  {entry['count']}x  {name}  {path}  ({action})")
        lines.append(f"{'':<24}restore: MpCmdRun.exe -Restore -ListAll, then -Restore -Name <threat> -All (README 5.1)")
    else:
        lines.append(f"{'  detections':<22} none under C:\\bunkerweb in the last {DEFENDER_DAYS} days{'' if elevated else ' (that a non-elevated shell can see)'}")
    return lines, problems


def cmd_defender(_args) -> int:
    lines, problems = defender_report()
    print("\n".join(lines))
    return 1 if problems else 0


def cmd_reload(_args) -> int:
    v = variables()
    api_ip = v.get("API_LISTEN_IP", "127.0.0.1").strip() or "127.0.0.1"
    api_port = v.get("API_HTTP_PORT", "5000").strip() or "5000"
    # BunkerWeb allows one reload at a time, from the signal until the new workers are up (they remove the marker about
    # five seconds later), and answers 503 after waiting four seconds for the one in flight. The scheduler retries such
    # a 503 as well: so do we, instead of failing right after the scheduler's own (startup/job) reload.
    deadline = time.monotonic() + 90
    while True:
        code, body = http(
            f"http://{api_ip}:{api_port}/reload?test=yes",
            method="POST",
            host=v.get("API_SERVER_NAME", "bwapi").strip() or "bwapi",
            token=v.get("API_TOKEN", "").strip(),
            timeout=60,
        )
        if code != 503 or time.monotonic() >= deadline:
            break
        print("Another reload or a configuration generation is in progress, waiting ...", file=sys.stderr)
        time.sleep(3)
    print(body.strip())
    if code == 503 and RELOAD_MARKER.exists():
        age = time.time() - RELOAD_MARKER.stat().st_mtime
        print(f"{RELOAD_MARKER} is {age:.0f}s old (BunkerWeb clears it itself after five minutes; Restart-Service bunkerweb-nginx clears it at once).", file=sys.stderr)
    try:
        return 0 if code == 200 and json.loads(body).get("status") == "success" else 1
    except ValueError:
        return 1


def cmd_reload_scheduler(_args) -> int:
    handle = kernel32.OpenEventW(0x0002, False, SCHEDULER_RELOAD_EVENT)  # EVENT_MODIFY_STATE
    if not handle:
        error = ctypes.get_last_error()
        if error == 5:
            print("Access denied: run this command from an elevated (administrator) shell (error 5).", file=sys.stderr)
        else:
            print(f"The scheduler is not running (error {error}).", file=sys.stderr)
        return 1
    try:
        ok = kernel32.SetEvent(handle)
    finally:
        kernel32.CloseHandle(handle)
    print("Reload requested - the scheduler regenerates and applies the configuration (see: bwctl logs scheduler).")
    return 0 if ok else 1


def cmd_restart(args) -> int:
    targets = [s if s.startswith("bunkerweb-") else f"bunkerweb-{s}" for s in args] or [
        s for s in SERVICES if service_state(s) not in ("not installed",) and (s != "bunkerweb-api" or service_state(s) == "running")
    ]
    script = "; ".join(f"Restart-Service -Force -Name '{s}'" for s in targets)
    return subprocess.run(["powershell.exe", "-NoProfile", "-Command", "$ErrorActionPreference='Stop'; " + script]).returncode


def cmd_firewall(_args) -> int:
    v = variables()
    try:
        ports = sorted({port_setting(v, "HTTP_PORT", "80"), port_setting(v, "HTTPS_PORT", "443")}, key=int)
    except ValueError as e:
        print(e, file=sys.stderr)
        return 1
    script = (
        "$ErrorActionPreference='Stop'; "
        "Remove-NetFirewallRule -Group 'BunkerWeb' -ErrorAction SilentlyContinue; "
        "New-NetFirewallRule -Group 'BunkerWeb' -DisplayName 'BunkerWeb HTTP/HTTPS' -Direction Inbound -Protocol TCP "
        f"-LocalPort {','.join(ports)} -Action Allow -Profile Any | Out-Null"
    )
    code = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script]).returncode
    if code == 0:
        print(f"Windows Firewall: inbound TCP {', '.join(ports)} allowed (rule group 'BunkerWeb').")
    return code


def cmd_test(_args) -> int:
    return subprocess.run([NGINX_EXE, "-t", "-e", "C:/bunkerweb/var/log/bunkerweb/error.log"], cwd=ROOT_DIR).returncode


def cmd_logs(args) -> int:
    lines = 50
    if "-n" in args:
        i = args.index("-n")
        lines = int(args[i + 1])
        args = args[:i] + args[i + 2 :]
    name = args[0] if args else "error"
    if name.startswith("service-"):
        component = name.split("-", 1)[1]
        candidates = sorted((LOG_DIR / "service").glob(f"bunkerweb-{component}*.log"), key=lambda p: p.stat().st_mtime)
        path = candidates[-1] if candidates else None
    else:
        path = LOG_DIR / f"{name}.log"
    if not path or not path.is_file():
        print(f"No such log: {name}", file=sys.stderr)
        return 1
    with path.open("rb") as file:
        file.seek(0, 2)
        size = file.tell()
        file.seek(max(0, size - 256 * 1024))
        content = file.read().decode("utf-8", "replace").splitlines()
    print(f"==> {path} <==")
    print("\n".join(content[-lines:]))
    return 0


COMMANDS = {
    "status": cmd_status,
    "defender": cmd_defender,
    "reload": cmd_reload,
    "reload-scheduler": cmd_reload_scheduler,
    "restart": cmd_restart,
    "firewall": cmd_firewall,
    "test": cmd_test,
    "logs": cmd_logs,
}

if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in COMMANDS:
        print(__doc__)
        sys.exit(2)
    sys.exit(COMMANDS[sys.argv[1]](sys.argv[2:]))
