"""Manage this project's isolated Windows Neo4j development instance.

Run with .venv/Scripts/python.exe scripts/neo4j_dev.py prepare|start|check|status|stop.
No Windows service is installed, started, stopped, or modified. The distribution's
lib/ and logging XML files are read only; all writable state is under runtime/neo4j.
Only missing NEO4J_* keys are appended to backend/.env. Credentials are never output.

Neo4j 5.25.1's own Windows launcher uses the Java entry points used below. Calling
them directly avoids an extra PowerShell launcher, including signature lookup delays.
Official references (also validated with the installed neo4j-admin):
https://neo4j.com/docs/operations-manual/current/configuration/file-locations/
https://neo4j.com/docs/operations-manual/current/configuration/set-initial-password/
"""

from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import struct
import subprocess
import sys
import time


ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "runtime" / "neo4j"
ENV_FILE = ROOT / "backend" / ".env"
STATE_FILE = RUNTIME / "run" / "project-process.json"
OWNER_FILE = RUNTIME / "project-instance.json"
AUTH_MARKER = RUNTIME / "run" / "initial-password-set.json"
URI = "bolt://127.0.0.1:17687"
BOLT_PORT = 17687
DEFAULT_HOME = Path("D:/neo4j-community-5.25.1")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def save_json(path: Path, value: dict) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def read_json(path: Path) -> dict | None:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def owned_runtime(home: Path, create: bool = False) -> None:
    expected = {"project_root": str(ROOT), "neo4j_home": str(home)}
    marker = read_json(OWNER_FILE)
    if marker is None:
        if not create:
            raise RuntimeError("Project instance is not prepared; run prepare first.")
        if RUNTIME.exists() and any(RUNTIME.iterdir()):
            raise RuntimeError("Refusing to adopt an unmarked, nonempty runtime directory.")
        RUNTIME.mkdir(parents=True, exist_ok=True)
        save_json(OWNER_FILE, expected)
    elif marker != expected:
        raise RuntimeError("Runtime ownership marker differs; refusing to use this directory.")


def credentials(create: bool = False) -> dict[str, str]:
    from dotenv import dotenv_values

    # Read dotenv without interpolation. Never print its values or unrelated keys.
    values = dotenv_values(ENV_FILE, interpolate=False) if ENV_FILE.exists() else {}
    keys = ("NEO4J_URI", "NEO4J_USERNAME", "NEO4J_PASSWORD", "NEO4J_DATABASE")
    existing = {key: values[key] for key in keys if key in values}
    if any(value is None or not value.strip() for value in existing.values()):
        raise RuntimeError("An existing NEO4J_* entry is blank; refusing to replace it.")
    defaults = {
        "NEO4J_URI": URI,
        "NEO4J_USERNAME": "neo4j",
        "NEO4J_DATABASE": "neo4j",
    }
    for key, expected in defaults.items():
        if key in existing and existing[key] != expected:
            raise RuntimeError(f"{key} differs from this isolated instance; left unchanged.")
    if not create and len(existing) != len(keys):
        raise RuntimeError("NEO4J_* configuration is incomplete; run prepare first.")
    if create:
        if "NEO4J_PASSWORD" not in existing:
            if AUTH_MARKER.exists() or any_files(RUNTIME / "data"):
                raise RuntimeError("Existing data has no configured password; no password reset is permitted.")
            defaults["NEO4J_PASSWORD"] = secrets.token_urlsafe(32)
        missing = {key: value for key, value in defaults.items() if key not in existing}
        if missing:
            # Append to the current file, preserving every existing byte and all
            # MySQL/embedding entries. Never rewrite it from a stale parsed copy.
            ENV_FILE.parent.mkdir(parents=True, exist_ok=True)
            with ENV_FILE.open("a+b") as stream:
                stream.seek(0, os.SEEK_END)
                size = stream.tell()
                if size:
                    stream.seek(-1, os.SEEK_END)
                    needs_newline = stream.read(1) not in (b"\n", b"\r")
                else:
                    needs_newline = False
                stream.seek(0, os.SEEK_END)
                prefix = b"\n" if needs_newline else b""
                content = "".join(f"{key}={value}\n" for key, value in missing.items())
                stream.write(prefix + content.encode("utf-8"))
                stream.flush()
                os.fsync(stream.fileno())
        values = dotenv_values(ENV_FILE, interpolate=False)
    return {key: str(values[key]) for key in keys}


def any_files(directory: Path) -> bool:
    return directory.exists() and any(item.is_file() for item in directory.rglob("*"))


def java_path() -> Path:
    executable = shutil.which("java")
    if not executable:
        raise RuntimeError("Java is not on PATH.")
    return Path(executable).resolve()


def java_command(home: Path, admin: bool, args: list[str]) -> list[str]:
    entry = "Neo4jAdminCommand" if admin else "Neo4jCommand"
    return [str(java_path()), "-cp", str(home / "lib" / "*"),
            f"-Dbasedir={RUNTIME.as_posix()}", f"org.neo4j.server.startup.{entry}", *args]


def instance_env(home: Path) -> dict[str, str]:
    env = os.environ.copy()
    # Even fallback locations such as certificates/ stay inside the project.
    # Only the bootloader classpath and server.directories.lib use the binary home.
    env["NEO4J_HOME"] = str(RUNTIME)
    env["NEO4J_CONF"] = str(RUNTIME / "conf")
    # The helper does not use Docker's NEO4J_AUTH mechanism or pass a secret to
    # the running server through the environment.
    env.pop("NEO4J_AUTH", None)
    return env


def run_admin(home: Path, args: list[str], secret: bool = False) -> None:
    try:
        result = subprocess.run(
            java_command(home, True, args), cwd=RUNTIME, env=instance_env(home),
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=60, creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired):
        # Do not stringify exceptions: subprocess exceptions include argv.
        raise RuntimeError("Neo4j admin invocation failed; command arguments are withheld.") from None
    if result.returncode:
        if not secret:
            print(result.stdout.strip())
            print(result.stderr.strip(), file=sys.stderr)
        raise RuntimeError("Neo4j admin command failed; no credentials are displayed.")
    if not secret:
        print(result.stdout.strip())
        if result.stderr.strip():
            print(result.stderr.strip(), file=sys.stderr)


def prepare(home: Path) -> None:
    if not (home / "lib").is_dir() or not (home / "bin" / "neo4j-admin.bat").is_file():
        raise RuntimeError("The specified Neo4j Windows distribution is missing.")
    owned_runtime(home, create=True)
    for name in ("conf", "data", "logs", "run", "plugins", "import", "transactions", "tmp", "scripts", "licenses", "certificates"):
        (RUNTIME / name).mkdir(exist_ok=True)
    for name in ("server-logs.xml", "user-logs.xml"):
        destination = RUNTIME / "conf" / name
        if not destination.exists():
            shutil.copyfile(home / "conf" / name, destination)
    path = lambda name: (RUNTIME / name).as_posix()
    service_setting = "server.windows_service_name=grid-insight-neo4j-dev"
    config = "\n".join([
        "# Managed by scripts/neo4j_dev.py; no global Windows service is used.",
        f"server.directories.data={path('data')}",
        f"server.directories.logs={path('logs')}",
        f"server.directories.run={path('run')}",
        f"server.directories.plugins={path('plugins')}",
        f"server.directories.import={path('import')}",
        f"server.directories.transaction.logs.root={path('transactions')}",
        f"server.directories.script.root={path('scripts')}",
        f"server.directories.licenses={path('licenses')}",
        f"server.directories.lib={(home / 'lib').as_posix()}",
        f"server.logs.config={path('conf/server-logs.xml')}",
        f"server.logs.user.config={path('conf/user-logs.xml')}",
        f"server.jvm.additional=-Djava.io.tmpdir={path('tmp')}",
        "server.memory.heap.initial_size=256m",
        "server.memory.heap.max_size=512m",
        "server.memory.pagecache.size=128m",
        "server.default_listen_address=127.0.0.1",
        "server.default_advertised_address=127.0.0.1",
        service_setting,
        "server.bolt.enabled=true",
        "server.bolt.listen_address=127.0.0.1:17687",
        "server.bolt.advertised_address=127.0.0.1:17687",
        "server.http.enabled=false",
        "server.http.listen_address=127.0.0.1:17474",
        "server.https.enabled=false",
        "dbms.security.auth_enabled=true",
        "dbms.usage_report.enabled=false",
        "",
    ])
    config_file = RUNTIME / "conf" / "neo4j.conf"
    current = config_file.read_text(encoding="utf-8") if config_file.exists() else None
    # Migrate only the previously generated configuration. Neo4j's Windows
    # launcher probes the service name even when starting a console instance.
    previous_config = config.replace(service_setting + "\n", "", 1)
    if current not in (None, config, previous_config):
        raise RuntimeError("Project configuration was edited; refusing to overwrite it.")
    if current != config:
        config_file.write_text(config, encoding="utf-8", newline="\n")
    run_admin(home, ["server", "validate-config"])
    values = credentials(create=True)
    if not AUTH_MARKER.exists():
        # set-initial-password is strictly first-start only. A partial earlier
        # setup with existing files is not retried or treated as a password reset.
        if any_files(RUNTIME / "data") or any_files(RUNTIME / "transactions"):
            raise RuntimeError("Refusing initial password setup against existing data.")
        run_admin(home, ["dbms", "set-initial-password", "--require-password-change=false",
                         values["NEO4J_PASSWORD"]], secret=True)
        save_json(AUTH_MARKER, {"initialized_at": utc_now(), "initial_user": "neo4j"})
    print("Project instance prepared; credentials remain only in backend/.env.")


def win_kernel():
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                                wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    kernel.GetProcessTimes.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.FILETIME),
                                      ctypes.POINTER(wintypes.FILETIME), ctypes.POINTER(wintypes.FILETIME),
                                      ctypes.POINTER(wintypes.FILETIME)]
    return kernel


def process_identity(pid: int) -> dict | None:
    kernel = win_kernel()
    handle = kernel.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        created, exited, kernel_time, user_time = (wintypes.FILETIME() for _ in range(4))
        if not kernel.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(exited),
                                      ctypes.byref(kernel_time), ctypes.byref(user_time)):
            return None
        # A terminated process can retain a handle briefly; do not consider it live.
        if exited.dwHighDateTime or exited.dwLowDateTime:
            return None
        image = ctypes.create_unicode_buffer(32768)
        size = wintypes.DWORD(len(image))
        if not kernel.QueryFullProcessImageNameW(handle, 0, image, ctypes.byref(size)):
            return None
        return {"pid": pid, "created_ticks": (created.dwHighDateTime << 32) | created.dwLowDateTime,
                "image": image.value}
    finally:
        kernel.CloseHandle(handle)


def same_process(identity: dict) -> bool:
    return process_identity(int(identity["pid"])) == identity


def descendants(launcher_pid: int) -> set[int]:
    class Entry(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                    ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
                    ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", wintypes.LONG),
                    ("dwFlags", wintypes.DWORD), ("szExeFile", wintypes.WCHAR * 260)]

    kernel = win_kernel()
    kernel.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
    kernel.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
    snapshot = kernel.CreateToolhelp32Snapshot(2, 0)
    if snapshot == ctypes.c_void_p(-1).value:
        raise RuntimeError("Cannot inspect the project process tree.")
    parents = {}
    try:
        item = Entry()
        item.dwSize = ctypes.sizeof(item)
        ok = kernel.Process32FirstW(snapshot, ctypes.byref(item))
        while ok:
            parents[item.th32ProcessID] = item.th32ParentProcessID
            ok = kernel.Process32NextW(snapshot, ctypes.byref(item))
    finally:
        kernel.CloseHandle(snapshot)
    family = {launcher_pid}
    while True:
        expanded = family | {pid for pid, parent in parents.items() if parent in family}
        if expanded == family:
            return family
        family = expanded


def bolt_listeners() -> list[dict]:
    class Row(ctypes.Structure):
        _fields_ = [(key, wintypes.DWORD) for key in
                    ("state", "local_address", "local_port", "remote_address", "remote_port", "pid")]

    api = ctypes.WinDLL("iphlpapi", use_last_error=True)
    size = wintypes.DWORD(0)
    api.GetExtendedTcpTable(None, ctypes.byref(size), False, 2, 3, 0)  # IPv4, owner PID listeners
    buffer = ctypes.create_string_buffer(size.value)
    if api.GetExtendedTcpTable(buffer, ctypes.byref(size), False, 2, 3, 0):
        raise RuntimeError("Cannot inspect the project Bolt listener.")
    count = ctypes.cast(buffer, ctypes.POINTER(wintypes.DWORD)).contents.value
    result = []
    for index in range(count):
        row = Row.from_buffer(buffer, 4 + index * ctypes.sizeof(Row))
        if socket.ntohs(row.local_port & 0xFFFF) == BOLT_PORT:
            result.append({"address": socket.inet_ntoa(struct.pack("<L", row.local_address)),
                           "port": BOLT_PORT, "pid": row.pid})
    return result


def verify_connection(check_auth: bool = False) -> dict:
    from neo4j import GraphDatabase
    from neo4j.exceptions import AuthError

    values = credentials()
    try:
        with GraphDatabase.driver(URI, auth=(values["NEO4J_USERNAME"], values["NEO4J_PASSWORD"]),
                                  connection_timeout=5) as driver:
            driver.verify_connectivity()
            with driver.session(database=values["NEO4J_DATABASE"]) as session:
                if session.run("RETURN 1 AS ok").single()["ok"] != 1:
                    raise RuntimeError("Project database health query failed.")
                component = session.run("CALL dbms.components() YIELD versions, edition "
                                        "RETURN versions[0] AS version, edition").single()
                summary = {"connected": True, "version": component["version"],
                           "edition": component["edition"], "database": values["NEO4J_DATABASE"]}
        if check_auth:
            try:
                with GraphDatabase.driver(URI, auth=(values["NEO4J_USERNAME"], secrets.token_urlsafe(32)),
                                          connection_timeout=5) as invalid_driver:
                    invalid_driver.verify_connectivity()
            except AuthError:
                summary["invalid_credentials_rejected"] = True
            else:
                raise RuntimeError("Authentication verification failed; invalid credentials were accepted.")
        return summary
    except RuntimeError:
        raise
    except Exception as exc:
        # Driver errors may embed values supplied by callers. Only expose type.
        raise RuntimeError(f"Project Neo4j connectivity check failed ({type(exc).__name__}).") from None


def start(home: Path, timeout: int) -> None:
    prepare(home)
    previous = read_json(STATE_FILE)
    if previous and any(same_process(item) for item in previous.get("processes", [])):
        current = status(home)
        if not current["running"]:
            raise RuntimeError("Recorded project processes remain without their Bolt listener; use status/stop first.")
        current["health"] = verify_connection()
        print(json.dumps(current, indent=2))
        return
    if bolt_listeners():
        raise RuntimeError("Port 17687 is already occupied; no process was changed.")
    startup = subprocess.STARTUPINFO()
    startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startup.wShowWindow = 0  # SW_HIDE: background helper must not open a visible console.
    # The Codex/PTY parent may ignore CTRL_C. Windows inherits that flag into
    # children unless it is explicitly cleared before creating their console.
    kernel = win_kernel()
    kernel.SetConsoleCtrlHandler.argtypes = [ctypes.c_void_p, wintypes.BOOL]
    kernel.SetConsoleCtrlHandler(None, False)
    with (RUNTIME / "logs" / "console.log").open("ab") as log:
        process = subprocess.Popen(
            java_command(home, False, ["console"]), cwd=RUNTIME, env=instance_env(home),
            stdin=subprocess.DEVNULL, stdout=log, stderr=log, close_fds=True,
            startupinfo=startup, creationflags=subprocess.CREATE_NEW_CONSOLE,
        )
    identity = process_identity(process.pid)
    if identity is None:
        raise RuntimeError("Project launcher exited immediately; inspect runtime/neo4j/logs/console.log.")
    state = {"project_root": str(ROOT), "started_at": utc_now(), "launcher": identity,
             "processes": [identity], "uri": URI, "http_enabled": False}
    save_json(STATE_FILE, state)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError("Project launcher exited; inspect runtime/neo4j/logs/console.log.")
        family = descendants(process.pid)
        identities = [process_identity(pid) for pid in family]
        state["processes"] = [item for item in identities if item is not None]
        save_json(STATE_FILE, state)
        listeners = bolt_listeners()
        if listeners:
            if any(item["pid"] not in family or item["address"] != "127.0.0.1" for item in listeners):
                raise RuntimeError("Bolt listener ownership/address differs; refusing to adopt it.")
            try:
                state["health"] = verify_connection(check_auth=True)
            except RuntimeError:
                time.sleep(0.5)
                continue
            state["listeners"] = listeners
            save_json(STATE_FILE, state)
            print(json.dumps(status(home), indent=2))
            return
        time.sleep(0.5)
    raise RuntimeError("Startup timed out; project PID record is retained for status/stop.")


def status(home: Path) -> dict:
    owned_runtime(home)
    state = read_json(STATE_FILE)
    processes = [item for item in (state or {}).get("processes", []) if same_process(item)]
    listeners = bolt_listeners()
    expected_pids = {item["pid"] for item in processes}
    owned_listeners = [item for item in listeners if item["pid"] in expected_pids]
    return {"running": bool(processes and owned_listeners), "processes": processes,
            "listeners": owned_listeners, "uri": URI, "http_enabled": False,
            "runtime": str(RUNTIME), "pid_record": str(STATE_FILE)}


def stop(home: Path, timeout: int) -> None:
    owned_runtime(home)
    state = read_json(STATE_FILE)
    if not state:
        print("No project PID record; no process was changed.")
        return
    if state.get("project_root") != str(ROOT):
        raise RuntimeError("PID record ownership differs; refusing to signal a process.")
    launcher = state["launcher"]
    if not same_process(launcher):
        if any(same_process(item) for item in state.get("processes", [])):
            raise RuntimeError("Launcher is gone but a recorded child remains; no unrelated process is stopped.")
        print("Recorded project processes have exited; no process was changed.")
        return
    kernel = win_kernel()
    kernel.AttachConsole.argtypes = [wintypes.DWORD]
    kernel.SetConsoleCtrlHandler.argtypes = [ctypes.c_void_p, wintypes.BOOL]
    kernel.GenerateConsoleCtrlEvent.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel.GetConsoleWindow.restype = wintypes.HWND
    kernel.FreeConsole()
    if not kernel.AttachConsole(int(launcher["pid"])):
        raise RuntimeError("Cannot attach to the verified project console; no forced process termination was attempted.")
    console_window = kernel.GetConsoleWindow()
    try:
        kernel.SetConsoleCtrlHandler(None, True)  # Ignore this helper's own CTRL_C.
        if not kernel.GenerateConsoleCtrlEvent(0, 0):  # CTRL_C only within this hidden project console.
            raise RuntimeError("Cannot signal the project console; no forced termination was attempted.")
    finally:
        kernel.FreeConsole()
    started = time.monotonic()
    console_close_requested = False
    while time.monotonic() - started < timeout:
        if not any(same_process(item) for item in state.get("processes", [])):
            print("Project Neo4j stopped; data and credentials retained.")
            return
        # An older launch may have inherited CTRL_C-ignore. Closing only its
        # verified hidden console sends CTRL_CLOSE_EVENT to that console's
        # processes (the JVM runs shutdown hooks); no taskkill/TerminateProcess
        # or Windows-service operation is used. Detach this helper first.
        if not console_close_requested and time.monotonic() - started >= 5:
            if not same_process(launcher) or not console_window:
                raise RuntimeError("Project console identity changed; refusing to close it.")
            user = ctypes.WinDLL("user32", use_last_error=True)
            user.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
            if not user.PostMessageW(console_window, 0x0010, 0, 0):  # WM_CLOSE
                raise RuntimeError("Cannot request closure of the verified project console.")
            console_close_requested = True
        time.sleep(0.25)
    raise RuntimeError("Project console shutdown timed out; no other Java process was terminated.")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "validate", "start", "check", "status", "stop", "restart"))
    parser.add_argument("--home", type=Path, default=DEFAULT_HOME)
    parser.add_argument("--timeout", type=int, default=45)
    args = parser.parse_args()
    if os.name != "nt":
        parser.error("This helper is for the Windows development installation.")
    if not 1 <= args.timeout <= 60:
        parser.error("--timeout must be between 1 and 60 seconds.")
    home = args.home.resolve()
    try:
        if args.action == "prepare":
            prepare(home)
        elif args.action == "validate":
            owned_runtime(home)
            run_admin(home, ["server", "validate-config"])
        elif args.action == "start":
            start(home, args.timeout)
        elif args.action == "check":
            owned_runtime(home)
            current = status(home)
            if not current["running"]:
                raise RuntimeError("No verified running project listener; connectivity check was not attempted.")
            print(json.dumps(verify_connection(check_auth=True), indent=2))
        elif args.action == "status":
            print(json.dumps(status(home), indent=2))
        elif args.action == "stop":
            stop(home, args.timeout)
        else:
            stop(home, args.timeout)
            start(home, args.timeout)
    except RuntimeError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
