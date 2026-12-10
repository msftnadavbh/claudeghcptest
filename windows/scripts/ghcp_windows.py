"""Switch Claude Desktop on Windows between GitHub Copilot and the previous third-party configuration.

Only %LOCALAPPDATA%\\Claude-3p\\configLibrary is changed: this tool owns one entry, its config file and
.ghcp-state.json. Other entries and their files are never edited. `off` restores the selection that was
active when `on` last switched to GitHub Copilot.
"""
import argparse
import contextlib
import ctypes
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import uuid

ROOT = Path(__file__).resolve().parents[1]
STATE = ".ghcp-state.json"
LOCK = ".ghcp.lock"
NAME = "GitHub Copilot"
OWNER = "_ghcpOwner"
POLICY_KEY = r"SOFTWARE\Policies\Claude"
# Desktop is identified by install location: the standalone Claude Code CLI is also claude.exe.
DESKTOP_EXE = re.compile(r"\\(?:WindowsApps\\Claude_[^\\]+\\app|AnthropicClaude\\app-[^\\]+)\\claude\.exe$", re.I)
STATE_KEYS = {"version", "id", "owner", "previousAppliedIdPresent", "previousAppliedId",
              "libraryExisted", "metaExisted", "backup"}
# Recorded when `on` changes Desktop's deploymentMode; absent in state written before this was tracked.
MODE_KEYS = {"previousDeploymentModePresent", "previousDeploymentMode"}
DESKTOP_CONFIG = "claude_desktop_config.json"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def is_within(path, base):
    path, base = os.path.normcase(os.path.abspath(path)), os.path.normcase(os.path.abspath(base))
    return path == base or path.startswith(base.rstrip(os.sep) + os.sep)


def is_reparse(path):
    return path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction())


def library_path():
    local = os.environ.get("LOCALAPPDATA", "")
    if not local or not os.path.isabs(local):
        raise ValueError("LOCALAPPDATA must be an absolute path")
    library = Path(local) / "Claude-3p" / "configLibrary"
    if os.environ.get("GHCP_TEST_FORBID_REAL_HOME") == "1":
        real = os.environ.get("GHCP_REAL_LOCALAPPDATA", "")
        if not real or is_within(library, Path(real) / "Claude-3p"):
            raise ValueError("test guard: refusing real LOCALAPPDATA")
    for part in (library.parent, library):
        if is_reparse(part):
            raise ValueError("refusing symlink or junction: " + str(part))
    return library


def processes():
    """Return (pid, image path) for processes visible to this user."""
    if os.name != "nt":
        return []
    from ctypes import wintypes
    psapi = ctypes.WinDLL("psapi")
    kernel = ctypes.WinDLL("kernel32")
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.QueryFullProcessImageNameW.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                  ctypes.POINTER(wintypes.DWORD))
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    pids = (wintypes.DWORD * 16384)()
    needed = wintypes.DWORD()
    if not psapi.EnumProcesses(pids, ctypes.sizeof(pids), ctypes.byref(needed)):
        raise OSError("cannot enumerate processes")
    result = []
    for pid in pids[:needed.value // ctypes.sizeof(wintypes.DWORD)]:
        handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            continue
        try:
            buffer = ctypes.create_unicode_buffer(32768)
            size = wintypes.DWORD(len(buffer))
            if kernel.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
                result.append((int(pid), buffer.value))
        finally:
            kernel.CloseHandle(handle)
    return result


def desktop_pids():
    return sorted(pid for pid, image in processes() if DESKTOP_EXE.search(image))


def policy_sources():
    if os.name != "nt":
        return []
    import winreg
    found = []
    for hive, label in ((winreg.HKEY_LOCAL_MACHINE, "HKLM"), (winreg.HKEY_CURRENT_USER, "HKCU")):
        try:
            with winreg.OpenKey(hive, POLICY_KEY) as key:
                if winreg.QueryInfoKey(key)[1]:
                    found.append(label + "\\" + POLICY_KEY)
        except FileNotFoundError:
            pass
    return found


def require_safe_to_write():
    policy = policy_sources()
    if policy:
        raise ValueError("Managed Claude policy overrides the local config library; refusing: " + ", ".join(policy))
    pids = desktop_pids()
    if pids:
        raise ValueError("Claude Desktop is running (PIDs " + ", ".join(map(str, pids)) + "). "
                         "Quit it from the tray icon (right-click > Quit) and re-run.")


def executable(value, what):
    path = Path(value)
    if not path.is_absolute() or not path.is_file():
        raise ValueError(what + " must be an absolute path to an existing file: " + str(value))
    for variable in ("OneDrive", "OneDriveCommercial", "OneDriveConsumer"):
        base = os.environ.get(variable)
        if base and is_within(path, base):
            raise ValueError(what + " is in a OneDrive folder; move the checkout to a local folder such as C:\\src: "
                             + str(path))
    return str(path)


def python_exe(value=None):
    path = value or sys.executable
    alias = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WindowsApps"
    if is_within(path, alias):
        raise ValueError("Python is the Microsoft Store app alias; pass --python with a real python.exe path")
    return executable(path, "Python")


def find_gh(value=None):
    return executable(value or shutil.which("gh") or "gh (not found on PATH)", "GitHub CLI")


def render(gh, python=None):
    helper = executable(str(ROOT / "bin" / "ghcp-mcp-headers.py"), "MCP headers helper")
    config = json.loads((ROOT / "config" / "ghcp.json").read_text(encoding="utf-8"))
    config["inferenceCredentialHelper"] = gh
    server = config["managedMcpServers"][0]
    server["headersHelper"] = python_exe(python)
    server["headersHelperArgs"] = ["-B", helper, gh]
    return config


def gh_signed_in(gh):
    try:
        result = subprocess.run([gh, "auth", "token", "--hostname", "github.com"], stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30,
                                check=False, creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def gh_active_account(gh):
    try:
        result = subprocess.run([gh, "auth", "status", "--hostname", "github.com", "--active"],
                                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30,
                                check=False, creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return None
    match = re.search(r"account (\S+)", result.stdout + result.stderr)
    return match.group(1) if match else None


def read_json(path, fallback):
    if is_reparse(path):
        raise ValueError("refusing symlink: " + str(path))
    value = json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else fallback
    if not isinstance(value, dict):
        raise ValueError("expected JSON object: " + str(path))
    return value


def write_json(path, value):
    if is_reparse(path):
        raise ValueError("refusing symlink: " + str(path))
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with open(temporary, "x", encoding="utf-8") as stream:
            json.dump(value, stream, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def load(library):
    meta = read_json(library / "_meta.json", {})
    entries = meta.get("entries", [])
    if not isinstance(entries, list) or any(not isinstance(e, dict) or not isinstance(e.get("id"), str) for e in entries):
        raise ValueError("invalid configLibrary entries in " + str(library / "_meta.json"))
    state = read_json(library / STATE, {})
    if state:
        try:
            if not STATE_KEYS <= set(state) <= STATE_KEYS | MODE_KEYS or state["version"] != 1:
                raise ValueError("unsupported state schema")
            if MODE_KEYS & set(state) and (not MODE_KEYS <= set(state)
                                           or type(state["previousDeploymentModePresent"]) is not bool):
                raise ValueError("invalid previous deployment mode")
            for key in ("id", "owner"):
                if str(uuid.UUID(state[key])) != state[key]:
                    raise ValueError("invalid " + key)
            if state["previousAppliedId"] is not None and not isinstance(state["previousAppliedId"], str):
                raise ValueError("invalid previous selection")
            own = next((e for e in entries if e["id"] == state["id"]), None)
            if own is not None and own.get(OWNER) != state["owner"]:
                raise ValueError("entry ownership mismatch")
        except (ValueError, TypeError, KeyError) as error:
            raise ValueError("Invalid " + STATE + ": " + str(error) + "; refusing changes. Backup: "
                             + str(state.get("backup"))) from error
    elif any(OWNER in e for e in entries):
        raise ValueError("a GitHub Copilot entry exists without " + STATE + "; refusing changes")
    return meta, state


@contextlib.contextmanager
def library_lock(library):
    path = library / LOCK
    try:
        descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        raise ValueError("another operation is running, or a stale lock remains: delete " + str(path)) from None
    os.close(descriptor)
    try:
        yield
    finally:
        path.unlink(missing_ok=True)


def backup(library):
    if not library.exists() or not any(library.iterdir()):
        return None
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    destination = library.with_name("configLibrary.backup-" + stamp)
    shutil.copytree(library, destination, ignore=shutil.ignore_patterns(LOCK, "*.tmp"))
    return destination


def desktop_config(library):
    """Desktop's own settings next to the library; deploymentMode "3p" makes it start in third-party mode."""
    path = library.parent / DESKTOP_CONFIG
    return path, read_json(path, {})


def mode_label(settings):
    return settings.get("deploymentMode", "not set") if isinstance(settings.get("deploymentMode"), str) \
        else repr(settings.get("deploymentMode", "not set"))


def describe(meta, identifier):
    if identifier is None:
        return "none"
    name = next((e.get("name") for e in meta.get("entries", []) if e["id"] == identifier), None)
    return (name or "<missing entry>") + " (" + (identifier or "empty") + ")"


def restore_previous(library, meta, state):
    """Point appliedId back at the recorded previous selection; return a note if impossible."""
    meta.pop("appliedId", None)
    previous = state["previousAppliedId"]
    if not state["previousAppliedIdPresent"] or previous is None:
        return None
    if previous == "":
        meta["appliedId"] = previous
        return None
    if (Path(previous).name == previous and previous not in (".", "..")
            and any(e["id"] == previous for e in meta.get("entries", []))
            and (library / (previous + ".json")).is_file()):
        meta["appliedId"] = previous
        return None
    return "Previous configuration " + previous + " no longer exists; no entry is selected. Choose one in Claude Desktop."


def commit(library, writes, dry_run, plan):
    """writes: ordered list of (path, value or None to delete)."""
    if dry_run:
        print(json.dumps(plan, indent=2))
        return False
    require_safe_to_write()
    library.mkdir(parents=True, exist_ok=True)
    with library_lock(library):
        for path, value in writes:
            if value is None:
                path.unlink(missing_ok=True)
            else:
                write_json(path, value)
    return True


def turn_on(gh=None, python=None, dry_run=False):
    library = library_path()
    if not dry_run:
        require_safe_to_write()
    gh = find_gh(gh)
    config = render(gh, python)
    if not gh_signed_in(gh):
        raise ValueError("GitHub CLI is not signed in; run: gh auth login --hostname github.com "
                         "(switch accounts with: gh auth switch --hostname github.com --user USERNAME)")
    existed, meta_existed = library.exists(), (library / "_meta.json").exists()
    meta, state = load(library)
    first = not state
    if first:
        state = {"version": 1, "id": str(uuid.uuid4()), "owner": str(uuid.uuid4()),
                 "previousAppliedIdPresent": False, "previousAppliedId": None,
                 "libraryExisted": existed, "metaExisted": meta_existed, "backup": None}
        if (library / (state["id"] + ".json")).exists():
            raise ValueError("generated ID collides with an existing file; re-run")
    identifier = state["id"]
    current = meta.get("appliedId")
    if current != identifier:
        state["previousAppliedIdPresent"] = "appliedId" in meta
        state["previousAppliedId"] = current
    settings_path, settings = desktop_config(library)
    previous_mode = mode_label(settings)
    if settings.get("deploymentMode") != "3p" or not MODE_KEYS <= set(state):
        state["previousDeploymentModePresent"] = "deploymentMode" in settings
        state["previousDeploymentMode"] = settings.get("deploymentMode")
    settings["deploymentMode"] = "3p"
    entries = meta.setdefault("entries", [])
    if not any(e["id"] == identifier for e in entries):
        entries.append({"id": identifier, "name": NAME, OWNER: state["owner"]})
    meta["appliedId"] = identifier
    own = library / (identifier + ".json")
    plan = {"action": "on", "library": str(library), "backupFirst": first and existed,
            "previousSelection": describe(meta, current) if current != identifier else "unchanged",
            "deploymentMode": {"path": str(settings_path), "from": previous_mode, "to": "3p"},
            "config": {"path": str(own), "value": config}, "metadata": meta, "state": state}
    if first and existed and not dry_run:
        state["backup"] = str(backup(library))
    # Library first, Desktop's mode switch last, so Desktop never starts 3p mode on a half-written library.
    writes = [(library / STATE, state), (own, config), (library / "_meta.json", meta), (settings_path, settings)]
    if not commit(library, writes, dry_run, plan):
        return
    print("GitHub Copilot: ON")
    if current != identifier:
        print("Saved previous selection: " + describe(meta, current) + " (restore with: off)")
    if previous_mode != "3p":
        print("Desktop mode: " + previous_mode + " -> 3p (third-party); 'off' restores " + previous_mode)
    if state["backup"]:
        print("Backup: " + state["backup"])
    print("Open Claude Desktop - it starts in third-party mode on GitHub Copilot.")


def restore_mode(settings, state):
    """Undo our deploymentMode change; leave it alone if it was 3p before or changed since."""
    if not MODE_KEYS <= set(state) or settings.get("deploymentMode") != "3p":
        return False
    if state["previousDeploymentModePresent"] and state["previousDeploymentMode"] == "3p":
        return False
    if state["previousDeploymentModePresent"]:
        settings["deploymentMode"] = state["previousDeploymentMode"]
    else:
        settings.pop("deploymentMode")
    return True


def turn_off(dry_run=False, remove=False):
    library = library_path()
    if not dry_run:
        require_safe_to_write()
    meta, state = load(library)
    if not state:
        print("GitHub Copilot is not installed in " + str(library) + "; nothing to do.")
        return
    identifier = state["id"]
    applied = meta.get("appliedId") == identifier
    if not applied and not remove:
        print("GitHub Copilot is already OFF (active: " + describe(meta, meta.get("appliedId")) + "); no changes.")
        return
    note = restore_previous(library, meta, state) if applied else None
    settings_path, settings = desktop_config(library)
    mode_changed = applied and restore_mode(settings, state)
    writes = [(settings_path, settings)] if mode_changed else []
    remove_meta = False
    if remove:
        meta["entries"] = [e for e in meta.get("entries", []) if e["id"] != identifier]
        remove_meta = not state["metaExisted"] and meta in ({}, {"entries": []})
        writes += [(library / "_meta.json", None if remove_meta else meta),
                   (library / (identifier + ".json"), None), (library / STATE, None)]
    else:
        writes.append((library / "_meta.json", meta))
    plan = {"action": "uninstall" if remove else "off", "library": str(library),
            "restoreSelection": describe(meta, meta.get("appliedId")),
            "deploymentMode": mode_label(settings) if mode_changed else "unchanged",
            "metadata": None if remove_meta else meta}
    if note:
        plan["note"] = note
    if remove and not dry_run:
        print("Backup: " + str(backup(library)))
    if not commit(library, writes, dry_run, plan):
        return
    if remove and not state["libraryExisted"] and not any(library.iterdir()):
        library.rmdir()
    print("GitHub Copilot: " + ("REMOVED" if remove else "OFF"))
    print(note or "Active selection: " + describe(meta, meta.get("appliedId")))
    if mode_changed:
        print("Desktop mode restored: " + mode_label(settings))
    print("Open Claude Desktop to use it.")


def status(gh=None):
    library = library_path()
    meta, state = load(library)
    _, settings = desktop_config(library)
    pids = desktop_pids()
    policy = policy_sources()
    applied = meta.get("appliedId")
    third_party = settings.get("deploymentMode") == "3p"
    if not state:
        mode = "not installed"
    elif applied == state["id"]:
        mode = "ON" if third_party else "SELECTED, but Desktop starts in first-party mode - run 'on' again"
    else:
        mode = "OFF (entry installed)"
    rows = [("GitHub Copilot", mode),
            ("Desktop mode", mode_label(settings) + (" (third-party)" if third_party else " (Claude account)")),
            ("Active entry", describe(meta, applied)),
            ("Entries", ", ".join(describe(meta, e["id"]) for e in meta.get("entries", [])) or "none")]
    if state and applied == state["id"]:
        restore = state["previousAppliedId"] if state["previousAppliedIdPresent"] else None
        restore_text = describe(meta, restore)
        if MODE_KEYS <= set(state) and third_party:
            previous = state["previousDeploymentMode"] if state["previousDeploymentModePresent"] else "not set"
            restore_text += ", mode " + str(previous)
        rows.append(("'off' restores", restore_text))
    rows.append(("Config library", str(library)))
    rows.append(("Claude Desktop", "running (PIDs " + ", ".join(map(str, pids)) + ") - quit before switching"
                 if pids else "not running"))
    rows.append(("Managed policy", ", ".join(policy) + " (local switching is ignored)" if policy else "none"))
    try:
        gh = find_gh(gh)
        account = gh_active_account(gh)
        auth = "signed in" + (" as " + account if account else "") if gh_signed_in(gh) else "NOT signed in"
        rows.append(("GitHub CLI", gh + " - " + auth))
    except ValueError as error:
        rows.append(("GitHub CLI", str(error)))
    width = max(len(label) for label, _ in rows)
    for label, value in rows:
        print(label.ljust(width) + " : " + value)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="ghcp",
                                     description="Switch Claude Desktop (Windows) between GitHub Copilot and your previous configuration.")
    parser.add_argument("action", nargs="?", default="status", choices=("on", "off", "status", "uninstall"),
                        help="on: select GitHub Copilot; off: restore previous selection; "
                             "status: show current state (default); uninstall: off and remove the Copilot entry")
    parser.add_argument("--dry-run", action="store_true", help="print planned changes without writing")
    parser.add_argument("--gh", help="absolute path to gh.exe (default: from PATH)")
    parser.add_argument("--python", help="absolute path to python.exe for the MCP headers helper (default: this Python)")
    args = parser.parse_args(argv)
    try:
        if args.action == "on":
            turn_on(args.gh, args.python, args.dry_run)
        elif args.action == "off":
            turn_off(args.dry_run)
        elif args.action == "uninstall":
            turn_off(args.dry_run, remove=True)
        else:
            status(args.gh)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print("error: " + str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.exit(main())
