#!/usr/bin/env python3
# Tonys OpenSurv Pro
# A modernization and fork of the original OpenSurv project (github.com/OpenSurv/OpenSurv)
# Licensed under GNU GPL v2.0
import datetime
import hashlib
import logging
import os
import platform
import queue
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time

import psutil
import requests
import Xlib.display
from flask import Flask, jsonify, render_template, request
from flask_cors import CORS
from werkzeug.serving import make_server

from core.ScheduleManager import ScheduleManager
from core.ScreenManager import ScreenManager
from core.util.config import BASE_DIR, cfg, get_local_version, resolve_logs_dir
from core.util.setuplogging import setup_logging
from core.util.splash import generate_splash_image, get_network_details

# Dynamic Version Info (read from version.txt)
VERSION = get_local_version()
fullversion_for_installer = f"Tonys OpenSurv Pro v{VERSION}"

logger = logging.getLogger("l_default")

WEB_DIR = os.path.join(BASE_DIR, "web")

# Initialize Flask App
app = Flask(
    __name__,
    static_folder=os.path.join(WEB_DIR, "static"),
    template_folder=os.path.join(WEB_DIR, "templates"),
)
CORS(app)

screenmanagers = []
monitors = []
schedule_manager = ScheduleManager()
_last_schedule_states = {}

# Thread-safe command queue so all ScreenManager & Pygame actions run strictly on the main thread
command_queue = queue.Queue()
shutdown_event = threading.Event()
_http_server = None
_sysinfo_lock = threading.Lock()
_gui_update_lock = threading.Lock()
_sys_pkg_lock = threading.Lock()
_sysinfo_cache = {"ts": 0.0, "data": {}}
_time_meta_cache = {"ts": 0.0, "data": None, "timezones": None}
_time_lock = threading.Lock()
_TZ_NAME_RE = re.compile(r"^[A-Za-z0-9_+\-]+(?:/[A-Za-z0-9_+\-]+){0,3}$")
_MANUAL_TIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}(?::\d{2})?$")
_last_cpu_times_sample = None
_last_cpu_percent = 0.0
_gui_info_cache = None
_static_sysinfo = None
_sys_update_state = {
    "running": False,
    "done": False,
    "success": None,
    "message": "",
    "output": "",
    "packages": [],
}
_VALID_APT_PKG_RE = re.compile(r"^[a-z0-9][a-z0-9+.\-]+(?::[a-z0-9]+)?$")

OPENSURV_GITHUB_REPO = "BigTonyTones/OpenSurvPro"
GUI_EDITOR_GITHUB_REPO = "BigTonyTones/Tonys-OpenSurv-Gui-Editor"
GUI_EDITOR_REPO_URL = "https://github.com/BigTonyTones/Tonys-OpenSurv-Gui-Editor.git"
GUI_EDITOR_DIR = os.path.join(BASE_DIR, "Tonys-OpenSurv-Gui-Editor")


def _get_static_system_info():
    """Gather immutable OS/hardware fields once instead of re-reading /proc on every poll."""
    global _static_sysinfo
    if _static_sysinfo is not None:
        return _static_sysinfo

    model = "Unknown Hardware"
    for path in ("/proc/device-tree/model", "/sys/firmware/devicetree/base/model"):
        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8", errors="replace") as f:
                    model_text = f.read().strip("\0").strip()
                    if model_text:
                        model = model_text
                        break
            except OSError:
                continue

    _static_sysinfo = {
        "os": f"{platform.system()} {platform.release()}",
        "hardware": model,
        "hostname": socket.gethostname(),
        "python_version": platform.python_version(),
    }
    # Prime leak-free CPU times baseline once (avoids psutil._last_cpu_times[tid] per-request thread leak)
    global _last_cpu_times_sample
    try:
        _last_cpu_times_sample = psutil.cpu_times()
    except Exception:
        _last_cpu_times_sample = None
    return _static_sysinfo


def _sample_cpu_percent():
    """Compute system-wide CPU % from psutil.cpu_times() delta without per-thread dict leaks."""
    global _last_cpu_times_sample, _last_cpu_percent
    try:
        cur = psutil.cpu_times()
        prev = _last_cpu_times_sample
        if prev is None:
            _last_cpu_times_sample = cur
            return _last_cpu_percent
        prev_total = sum(prev)
        cur_total = sum(cur)
        total_delta = cur_total - prev_total
        if total_delta <= 0:
            return _last_cpu_percent
        _last_cpu_times_sample = cur
        idle_prev = getattr(prev, "idle", 0.0) + getattr(prev, "iowait", 0.0)
        idle_cur = getattr(cur, "idle", 0.0) + getattr(cur, "iowait", 0.0)
        busy_delta = max(0.0, total_delta - (idle_cur - idle_prev))
        _last_cpu_percent = round(min(100.0, (busy_delta / total_delta) * 100.0), 1)
        return _last_cpu_percent
    except Exception:
        return _last_cpu_percent


def get_monitors():
    display = None
    try:
        display = Xlib.display.Display()
        root = display.screen().root

        monitor_list = []
        for i, m in enumerate(root.xrandr_get_monitors().monitors):
            connector = display.get_atom_name(m.name)
            monitor_list.append({
                "xdisplay_id": ":0.0",
                "monitor_id": connector,
                "monitor_number": i,
                "resolution": {
                    "width": m.width_in_pixels,
                    "height": m.height_in_pixels,
                },
                "x_offset": m.x,
                "y_offset": m.y,
            })
        if monitor_list:
            return monitor_list
    except Exception as e:
        logger.error(f"Error detecting monitors: {e}")
    finally:
        if display is not None:
            try:
                display.close()
            except Exception:
                pass

    return [{
        "xdisplay_id": ":0.0",
        "monitor_id": "DEFAULT",
        "monitor_number": 0,
        "resolution": {"width": 1920, "height": 1080},
        "x_offset": 0,
        "y_offset": 0,
    }]


def _get_network_interfaces():
    """Return non-loopback IPv4 network adapters with friendly labels."""
    adapters = []
    try:
        stats = {}
        try:
            stats = psutil.net_if_stats()
        except Exception:
            pass

        for iface, addrs in psutil.net_if_addrs().items():
            if iface == "lo" or iface.startswith(("veth", "docker", "br-", "virbr")):
                continue
            ipv4s = [
                a.address
                for a in addrs
                if getattr(a, "family", None) == socket.AF_INET
                and a.address
                and not a.address.startswith(("127.", "169.254."))
            ]
            if not ipv4s:
                continue
            low = iface.lower()
            if low.startswith(("wl", "wlan")):
                kind = "Wi-Fi"
                sort_key = (1, iface)
            elif low.startswith(("eth", "en")):
                kind = "Ethernet"
                sort_key = (0, iface)
            else:
                kind = "Network"
                sort_key = (2, iface)
            is_up = bool(stats[iface].isup) if iface in stats else True
            for addr in ipv4s:
                adapters.append((sort_key, {
                    "name": iface,
                    "type": kind,
                    "ip": addr,
                    "up": is_up,
                }))
    except Exception as e:
        logger.debug(f"Error enumerating network interfaces: {e}")
    adapters.sort(key=lambda item: item[0])
    return [item[1] for item in adapters]


def get_system_info():
    """Gathers technical specs of the host system with short caching to prevent poll contention."""
    now = time.monotonic()
    with _sysinfo_lock:
        if _sysinfo_cache["data"] and (now - _sysinfo_cache["ts"]) < 1.5:
            return dict(_sysinfo_cache["data"])

        try:
            static_info = _get_static_system_info()
            ip = "127.0.0.1"
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                    s.connect(("8.8.8.8", 1))
                    ip = s.getsockname()[0]
            except OSError:
                pass

            data = {
                **static_info,
                "cpu_usage": f"{_sample_cpu_percent():.1f}%",
                "memory": f"{psutil.virtual_memory().percent:.1f}%",
                "uptime": max(0, int(time.time() - psutil.boot_time())),
                "ip_address": ip,
                "network_interfaces": _get_network_interfaces(),
            }
            _sysinfo_cache["ts"] = now
            _sysinfo_cache["data"] = data
            return dict(data)
        except Exception as e:
            logger.error(f"Error gathering system info: {e}")
            return dict(_sysinfo_cache["data"]) if _sysinfo_cache["data"] else {}


def _version_to_tuple(version_str):
    parts = [int(p) for p in re.findall(r"\d+", str(version_str).lstrip("vV"))]
    if not parts:
        return (0, 0, 0)
    # Trim trailing zeros beyond 3 segments and pad up to 3 so "3.0" == "3.0.0"
    while len(parts) > 3 and parts[-1] == 0:
        parts.pop()
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts)


_github_release_cache = {}
_github_release_lock = threading.Lock()
_GITHUB_RELEASE_CACHE_TTL = 1800.0


def _fetch_latest_github_release_via_redirect(owner_repo):
    """Fallback when api.github.com is rate-limited: resolve /releases/latest HTTP redirect."""
    web_url = f"https://github.com/{owner_repo}/releases/latest"
    resp = requests.get(
        web_url,
        headers={"User-Agent": f"TonysOpenSurvPro/{VERSION}"},
        allow_redirects=False,
        timeout=6,
    )
    if resp.status_code in (301, 302, 303, 307, 308):
        loc = resp.headers.get("Location", "")
        m = re.search(r"/releases/tag/([^/?#]+)$", loc)
        if m:
            tag_name = m.group(1).strip()
            return {
                "tag": tag_name,
                "version": tag_name.lstrip("vV"),
                "name": tag_name,
                "url": f"https://github.com/{owner_repo}/releases/tag/{tag_name}",
            }, None
        if loc.rstrip("/").endswith("/releases"):
            return None, "No published releases found"
    if resp.status_code == 404:
        return None, "No published releases found"
    return None, f"GitHub returned HTTP {resp.status_code}"


def _fetch_latest_github_release(owner_repo, force_refresh=False):
    """Query GitHub Releases (with 30-min cache and redirect fallback on 403/429 rate limits)."""
    now_mono = time.monotonic()
    with _github_release_lock:
        entry = _github_release_cache.get(owner_repo)
        if not force_refresh and entry is not None and (now_mono - entry["ts"]) < _GITHUB_RELEASE_CACHE_TTL:
            return dict(entry["data"]) if entry["data"] else None, entry["err"]

    url = f"https://api.github.com/repos/{owner_repo}/releases/latest"
    release_data = None
    err = None

    resp = requests.get(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"TonysOpenSurvPro/{VERSION}",
        },
        timeout=6,
    )
    if resp.status_code == 404:
        err = "No published releases found"
    elif resp.status_code in (403, 429):
        release_data, err = _fetch_latest_github_release_via_redirect(owner_repo)
    elif resp.status_code != 200:
        err = f"GitHub API returned HTTP {resp.status_code}"
    else:
        data = resp.json() or {}
        tag_name = str(data.get("tag_name") or "").strip()
        if not tag_name:
            err = "Latest release has no tag_name"
        else:
            release_data = {
                "tag": tag_name,
                "version": tag_name.lstrip("vV"),
                "name": str(data.get("name") or tag_name).strip(),
                "url": data.get("html_url") or "",
            }

    if release_data is not None or err == "No published releases found":
        with _github_release_lock:
            _github_release_cache[owner_repo] = {"ts": now_mono, "data": release_data, "err": err}

    return (dict(release_data) if release_data else None), err


def _extract_version_from_text(text):
    if not text:
        return None
    match = re.search(r'^\s*VERSION\s*=\s*["\']([^"\']+)["\']', text, re.MULTILINE)
    return match.group(1).strip() if match else None


def _get_local_gui_editor_info(force_refresh=False):
    """Read local GUI Editor installation status, version, and git HEAD commit (cached between updates)."""
    global _gui_info_cache
    if _gui_info_cache is not None and not force_refresh:
        return dict(_gui_info_cache)

    info = {
        "installed": False,
        "local_version": None,
        "local_commit": None,
        "local_commit_full": None,
    }
    server_py = os.path.join(GUI_EDITOR_DIR, "server.py")
    if not os.path.isdir(GUI_EDITOR_DIR) or not os.path.isfile(server_py):
        _gui_info_cache = info
        return dict(info)

    info["installed"] = True
    try:
        with open(server_py, "r", encoding="utf-8", errors="replace") as f:
            info["local_version"] = _extract_version_from_text(f.read(4096))
    except OSError:
        pass

    try:
        res = subprocess.run(
            ["git", "-c", f"safe.directory={GUI_EDITOR_DIR}", "-C", GUI_EDITOR_DIR, "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if res.returncode == 0 and res.stdout.strip():
            full_sha = res.stdout.strip()
            info["local_commit_full"] = full_sha
            info["local_commit"] = full_sha[:7]
    except (subprocess.SubprocessError, FileNotFoundError, OSError):
        pass

    _gui_info_cache = info
    return dict(info)


def _check_gui_editor_update():
    """Check GitHub Releases for the latest Tonys OpenSurv Manager (GUI Editor) release."""
    local_info = _get_local_gui_editor_info(force_refresh=True)
    result = {
        "installed": local_info["installed"],
        "local_version": local_info["local_version"],
        "local_commit": local_info["local_commit"],
        "remote_version": None,
        "remote_tag": None,
        "release_url": None,
        "update_available": False,
    }
    if not local_info["installed"]:
        return result

    try:
        release, err = _fetch_latest_github_release(GUI_EDITOR_GITHUB_REPO)
        if err:
            result["error"] = err
            return result
        result["remote_tag"] = release["tag"]
        result["remote_version"] = release["version"]
        result["release_url"] = release["url"]
        if local_info["local_version"]:
            result["update_available"] = (
                _version_to_tuple(release["version"]) > _version_to_tuple(local_info["local_version"])
            )
        else:
            result["update_available"] = True
    except Exception as e:
        logger.debug(f"GUI Editor release check failed: {e}")
        result["error"] = "Could not reach GitHub Releases"

    return result


def _file_sha256(path):
    if not os.path.isfile(path):
        return None
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(8192), b""):
            h.update(chunk)
    return h.hexdigest()


def _enqueue_command(action, payload=None, wait=False, timeout=2.0):
    done = threading.Event() if wait else None
    command_queue.put((action, payload or {}, done))
    if done is not None:
        done.wait(timeout=timeout)


def _enqueue_delayed_command(action, delay=0.4):
    def _runner():
        time.sleep(delay)
        command_queue.put((action, {}, None))

    threading.Thread(target=_runner, daemon=True).start()


def _parse_monitor_index():
    """Optional monitor_index from JSON body or query string (None means all monitors)."""
    data = request.get_json(silent=True) or {}
    raw = data.get("monitor_index", request.args.get("monitor_index"))
    if raw is None or raw == "":
        return None
    try:
        idx = int(raw)
        if 0 <= idx < len(screenmanagers):
            return idx
    except (TypeError, ValueError):
        pass
    return None


# --- API Endpoints ---

@app.route("/")
def index():
    return render_template("index.html", version=VERSION)


@app.route("/api/status")
def status():
    try:
        sm_status = []
        for sm in list(screenmanagers):
            try:
                sm_status.append(sm.get_status())
            except Exception as e:
                logger.error(f"API: Error getting status for {sm.name}: {e}")

        gui_info = _get_local_gui_editor_info()
        return jsonify({
            "status": "online",
            "version": VERSION,
            "gui_editor_version": gui_info["local_version"],
            "gui_editor_installed": gui_info["installed"],
            "monitors": monitors,
            "screenmanagers": sm_status,
            "schedule": schedule_manager.get_status(num_monitors=len(screenmanagers)),
            "time_info": _get_time_info(),
            "system": get_system_info(),
        })
    except Exception as e:
        logger.error(f"API: Global status error: {e}")
        return jsonify({"status": "error", "message": str(e)}), 500


@app.route("/api/restart-service", methods=["POST"])
def restart_service():
    """Cleanly stops all child stream processes on the main thread and restarts OpenSurv."""
    logger.info("API: Restarting OpenSurv service...")
    _enqueue_delayed_command("restart", delay=0.4)
    return jsonify({"status": "success", "message": "Restarting..."})


@app.route("/api/reboot-host", methods=["POST"])
def reboot_host():
    """Cleanly shuts down streams and reboots the host machine."""
    logger.info("API: Rebooting host machine...")
    _enqueue_delayed_command("reboot", delay=0.4)
    return jsonify({"status": "success", "message": "Rebooting host..."})


@app.route("/api/check-update")
def check_update():
    local_version = get_local_version()
    payload = {
        "local": local_version,
        "update_available": False,
        "gui_editor": _check_gui_editor_update(),
    }
    try:
        release, err = _fetch_latest_github_release(OPENSURV_GITHUB_REPO)
        if err:
            payload["error"] = err
            return jsonify(payload)
        payload["remote"] = release["version"]
        payload["remote_tag"] = release["tag"]
        payload["release_url"] = release["url"]
        payload["update_available"] = _version_to_tuple(release["version"]) > _version_to_tuple(local_version)
        return jsonify(payload)
    except Exception as e:
        logger.error(f"Error checking for updates: {e}")
        payload["error"] = "Could not reach GitHub Releases"
        return jsonify(payload)


@app.route("/api/check-gui-update")
def check_gui_update():
    return jsonify(_check_gui_editor_update())


def _get_mpv_installed_info():
    """Return installed mpv CLI and Debian package version."""
    info = {"installed": False, "version": None, "dpkg_version": None}
    try:
        res = subprocess.run(
            ["mpv", "--version"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if res.returncode == 0 and res.stdout:
            first_line = res.stdout.splitlines()[0].strip()
            m = re.search(r"mpv\s+([^\s]+)", first_line)
            info["version"] = m.group(1) if m else first_line
            info["installed"] = True
    except (subprocess.SubprocessError, FileNotFoundError, OSError):
        pass

    try:
        dres = subprocess.run(
            ["dpkg-query", "-W", "-f=${Status}\t${Version}\n", "mpv"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if dres.returncode == 0 and "install ok installed" in dres.stdout:
            parts = dres.stdout.strip().split("\t")
            if len(parts) == 2 and parts[1]:
                info["dpkg_version"] = parts[1].strip()
                info["installed"] = True
    except (subprocess.SubprocessError, FileNotFoundError, OSError):
        pass
    return info


def _parse_apt_upgradable(stdout_text):
    """Parse `LANG=C apt list --upgradable` output into structured package records."""
    packages = []
    pat = re.compile(r"^([^/\s]+)/(\S+)\s+(\S+)\s+(\S+)\s+\[upgradable from:\s+([^\]]+)\]")
    for line in (stdout_text or "").splitlines():
        m = pat.match(line.strip())
        if not m:
            continue
        pkg_name, repo, new_ver, arch, cur_ver = m.groups()
        packages.append({
            "name": pkg_name,
            "repo": repo,
            "new_version": new_ver,
            "arch": arch,
            "current_version": cur_ver,
        })
    # Keep mpv pinned first if upgradable, then alphabetical
    packages.sort(key=lambda p: (0 if p["name"] == "mpv" else 1, p["name"]))
    return packages


@app.route("/api/check-system-updates", methods=["GET", "POST"])
def check_system_updates():
    """Refresh apt package index and return upgradable system packages + mpv status."""
    mpv_info = _get_mpv_installed_info()
    refresh = request.args.get("refresh", "1") != "0"

    if _sys_update_state.get("running"):
        return jsonify({
            "status": "busy",
            "mpv": mpv_info,
            "packages": [],
            "count": 0,
            "error": "A package upgrade is currently in progress.",
        }), 409

    if not shutil.which("apt-get") or not shutil.which("apt"):
        return jsonify({
            "status": "error",
            "mpv": mpv_info,
            "packages": [],
            "count": 0,
            "error": "APT package manager is not available on this system.",
        }), 400

    with _sys_pkg_lock:
        try:
            if refresh:
                upd = subprocess.run(
                    ["sudo", "apt-get", "update", "-qq"],
                    capture_output=True,
                    text=True,
                    timeout=90,
                )
                if upd.returncode != 0:
                    err_msg = (upd.stderr or upd.stdout or "apt-get update failed").strip()
                    logger.warning(f"API: apt-get update returned {upd.returncode}: {err_msg}")
                    return jsonify({
                        "status": "error",
                        "mpv": mpv_info,
                        "packages": [],
                        "count": 0,
                        "error": err_msg.splitlines()[-1] if err_msg else "apt-get update failed",
                    }), 500

            env = os.environ.copy()
            env["LANG"] = "C"
            env["LC_ALL"] = "C"
            listed = subprocess.run(
                ["apt", "list", "--upgradable"],
                capture_output=True,
                text=True,
                env=env,
                timeout=30,
            )
            packages = _parse_apt_upgradable(listed.stdout)
            mpv_pkg = next((p for p in packages if p["name"] == "mpv"), None)
            mpv_info["update_available"] = mpv_pkg is not None
            if mpv_pkg:
                mpv_info["candidate_version"] = mpv_pkg["new_version"]
                mpv_info["current_version"] = mpv_pkg["current_version"]

            return jsonify({
                "status": "success",
                "mpv": mpv_info,
                "packages": packages,
                "count": len(packages),
            })
        except subprocess.TimeoutExpired:
            return jsonify({
                "status": "error",
                "mpv": mpv_info,
                "packages": [],
                "count": 0,
                "error": "Timed out checking APT package updates.",
            }), 504
        except Exception as e:
            logger.exception("API: Error checking system updates")
            return jsonify({
                "status": "error",
                "mpv": mpv_info,
                "packages": [],
                "count": 0,
                "error": str(e),
            }), 500


@app.route("/api/apply-system-updates", methods=["POST"])
def apply_system_updates():
    """Upgrade all or selected APT packages in the background without blocking HTTP."""
    if not shutil.which("apt-get"):
        return jsonify({"status": "error", "message": "APT is not available on this host."}), 400

    body = request.get_json(silent=True) or {}
    mode = str(body.get("mode", "selected")).strip().lower()
    raw_packages = body.get("packages") or []

    if mode not in ("all", "selected"):
        return jsonify({"status": "error", "message": "Invalid update mode."}), 400

    validated_pkgs = []
    if mode == "selected":
        if not isinstance(raw_packages, list) or not raw_packages:
            return jsonify({"status": "error", "message": "Select at least one package to upgrade."}), 400
        for item in raw_packages:
            name = str(item).strip()
            if not _VALID_APT_PKG_RE.match(name):
                return jsonify({"status": "error", "message": f"Invalid package name: {name}"}), 400
            if name not in validated_pkgs:
                validated_pkgs.append(name)

    if not _sys_pkg_lock.acquire(blocking=False):
        return jsonify({"status": "error", "message": "A system package operation is already running."}), 409

    _sys_update_state.update({
        "running": True,
        "done": False,
        "success": None,
        "message": "Upgrading all packages..." if mode == "all" else f"Upgrading {len(validated_pkgs)} package(s)...",
        "output": "",
        "packages": list(validated_pkgs),
        "mpv_upgraded": ("mpv" in validated_pkgs) or (mode == "all"),
    })

    def _run_apt_upgrade():
        try:
            apt_opts = [
                "sudo",
                "env",
                "DEBIAN_FRONTEND=noninteractive",
                "apt-get",
            ]
            if mode == "all":
                cmd = apt_opts + [
                    "upgrade", "-y",
                    "-o", "Dpkg::Options::=--force-confdef",
                    "-o", "Dpkg::Options::=--force-confold",
                ]
            else:
                cmd = apt_opts + [
                    "install", "-y", "--only-upgrade",
                    "-o", "Dpkg::Options::=--force-confdef",
                    "-o", "Dpkg::Options::=--force-confold",
                    "--",
                ] + validated_pkgs

            logger.info(f"API: Running system package upgrade (mode={mode}, pkgs={validated_pkgs or 'ALL'})")
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
            )
            tail_lines = []
            for line in proc.stdout:
                cleaned = line.rstrip("\r\n")
                if cleaned:
                    tail_lines.append(cleaned)
                    if len(tail_lines) > 80:
                        tail_lines.pop(0)
                    _sys_update_state["output"] = "\n".join(tail_lines)
            rc = proc.wait(timeout=600)
            _sys_update_state["running"] = False
            _sys_update_state["done"] = True
            _sys_update_state["success"] = (rc == 0)
            _sys_update_state["message"] = (
                "System package upgrade completed."
                if rc == 0
                else f"Package upgrade exited with code {rc}."
            )
            logger.info(f"API: System package upgrade finished (rc={rc})")
        except Exception as e:
            logger.exception("API: System package upgrade failed")
            _sys_update_state["running"] = False
            _sys_update_state["done"] = True
            _sys_update_state["success"] = False
            _sys_update_state["message"] = f"Upgrade failed: {e}"
        finally:
            _sys_pkg_lock.release()

    threading.Thread(target=_run_apt_upgrade, daemon=True).start()
    return jsonify({"status": "started", "message": _sys_update_state["message"]}), 202


@app.route("/api/system-update-status")
def system_update_status():
    return jsonify(dict(_sys_update_state))


@app.route("/api/apply-gui-update", methods=["POST"])
def apply_gui_update():
    """Updates Tonys OpenSurv GUI Editor to the latest GitHub Release tag and restarts it in place."""
    server_py = os.path.join(GUI_EDITOR_DIR, "server.py")
    if not os.path.isdir(GUI_EDITOR_DIR) or not os.path.isfile(server_py):
        return jsonify({"status": "error", "message": "GUI Editor is not installed on this host."}), 400

    if not _gui_update_lock.acquire(blocking=False):
        return jsonify({"status": "error", "message": "GUI Editor update is already in progress."}), 409

    try:
        release, err = _fetch_latest_github_release(GUI_EDITOR_GITHUB_REPO)
        if err or not release:
            return jsonify({"status": "error", "message": err or "Could not find latest GitHub release."}), 502

        target_tag = release["tag"]
        if not re.match(r"^[A-Za-z0-9._-]+$", target_tag):
            return jsonify({"status": "error", "message": f"Invalid release tag: {target_tag}"}), 400

        logger.info(f"API: Updating Tonys OpenSurv GUI Editor to release {target_tag} in place...")
        req_file = os.path.join(GUI_EDITOR_DIR, "requirements.txt")
        req_hash_before = _file_sha256(req_file)

        # Fetch release tags and reset tracked files cleanly to the latest release tag
        git_base = ["sudo", "git", "-c", f"safe.directory={GUI_EDITOR_DIR}", "-C", GUI_EDITOR_DIR]
        fetch = subprocess.run(
            git_base + ["fetch", "--tags", "origin"],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if fetch.returncode != 0:
            err_msg = (fetch.stderr or fetch.stdout or "git fetch failed").strip()
            logger.error(f"API: GUI Editor git fetch failed: {err_msg}")
            return jsonify({"status": "error", "message": f"Could not fetch release {target_tag}: {err_msg}"}), 500

        reset = subprocess.run(
            git_base + ["reset", "--hard", target_tag],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if reset.returncode != 0:
            err_msg = (reset.stderr or reset.stdout or "git reset failed").strip()
            logger.error(f"API: GUI Editor git reset failed: {err_msg}")
            return jsonify({"status": "error", "message": f"Could not apply release {target_tag}: {err_msg}"}), 500

        subprocess.run(
            ["sudo", "chown", "-R", "opensurv:opensurv", GUI_EDITOR_DIR],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=30,
        )

        # Reinstall Python deps only if requirements.txt changed
        req_hash_after = _file_sha256(req_file)
        if req_hash_after and req_hash_after != req_hash_before:
            logger.info("API: GUI Editor requirements.txt changed, installing updated packages...")
            subprocess.run(
                ["sudo", "pip3", "install", "--upgrade", "--break-system-packages", "-r", req_file],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=180,
            )

        # Restart GUI Editor cleanly without touching LightDM or camera streams
        subprocess.run(
            ["sudo", "pkill", "-f", r"python3.*server\.py"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
        )
        time.sleep(0.8)

        gui_log = os.path.join(resolve_logs_dir(), "gui_editor.log")
        os.makedirs(os.path.dirname(gui_log), exist_ok=True)
        launch_cmd = (
            f"cd {shlex.quote(GUI_EDITOR_DIR)} && "
            f"nohup python3 {shlex.quote(server_py)} > {shlex.quote(gui_log)} 2>&1 &"
        )
        subprocess.Popen(
            ["sudo", "/bin/bash", "-c", launch_cmd],
            start_new_session=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

        # Wait briefly for port 6453 to come back online
        healthy = False
        for _ in range(15):
            time.sleep(0.4)
            try:
                resp = requests.get("http://127.0.0.1:6453/", timeout=1.5)
                if resp.status_code < 500:
                    healthy = True
                    break
            except Exception:
                continue

        updated = _get_local_gui_editor_info(force_refresh=True)
        ver_label = f"v{updated['local_version']}" if updated["local_version"] else (updated["local_commit"] or "latest")
        logger.info(f"API: GUI Editor updated to {ver_label} (commit={updated['local_commit']}, online={healthy})")
        return jsonify({
            "status": "success",
            "version": updated["local_version"],
            "commit": updated["local_commit"],
            "restarted": healthy,
            "message": f"GUI Editor updated to {ver_label}" + (" and restarted." if healthy else " (starting up)."),
        })
    except subprocess.TimeoutExpired:
        logger.error("API: GUI Editor update timed out")
        return jsonify({"status": "error", "message": "GUI Editor update timed out."}), 504
    except Exception as e:
        logger.exception("API: Unexpected error updating GUI Editor")
        return jsonify({"status": "error", "message": str(e)}), 500
    finally:
        _gui_update_lock.release()


@app.route("/api/apply-update", methods=["POST"])
def apply_update():
    """Checks out the latest GitHub Release tag and runs the auto installer detached from LightDM."""
    repo_path_file = os.path.join(BASE_DIR, ".repo_path")
    if not os.path.isfile(repo_path_file):
        logger.error("API: .repo_path file not found. Cannot auto update.")
        return jsonify({"status": "error", "message": ".repo_path not found; please update via terminal."}), 400

    try:
        with open(repo_path_file, "r", encoding="utf-8") as f:
            repo_path = f.read().strip()
    except OSError as e:
        logger.error(f"API: Failed reading .repo_path: {e}")
        return jsonify({"status": "error", "message": "Could not read .repo_path."}), 500

    install_script = os.path.join(repo_path, "install.sh")
    if not os.path.isdir(repo_path) or not os.path.isfile(install_script):
        logger.error(f"API: Invalid repo_path '{repo_path}'. Cannot auto update.")
        return jsonify({"status": "error", "message": "Repository path is invalid."}), 400

    try:
        release, err = _fetch_latest_github_release(OPENSURV_GITHUB_REPO)
    except Exception as e:
        return jsonify({"status": "error", "message": f"Could not reach GitHub Releases: {e}"}), 502

    if err or not release:
        return jsonify({"status": "error", "message": err or "No published release found."}), 502

    target_tag = release["tag"]
    if not re.match(r"^[A-Za-z0-9._-]+$", target_tag):
        return jsonify({"status": "error", "message": f"Invalid release tag: {target_tag}"}), 400

    logger.info(f"API: Scheduling auto-update to release {target_tag} in {repo_path}")

    def _run_update():
        try:
            time.sleep(1)
            quoted_repo = shlex.quote(repo_path)
            quoted_tag = shlex.quote(target_tag)
            update_cmd = f"cd {quoted_repo} && git fetch --tags origin && git checkout -f {quoted_tag} && ./install.sh --auto"
            # Detach into a transient systemd unit so `systemctl stop lightdm` inside install.sh
            # does not terminate the installer process halfway through.
            if shutil.which("systemd-run"):
                unit_name = f"opensurv-updater-{int(time.time())}"
                subprocess.Popen(
                    ["sudo", "systemd-run", "--unit", unit_name, "/bin/bash", "-c", update_cmd],
                    start_new_session=True,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            else:
                subprocess.Popen(
                    ["sudo", "nohup", "/bin/bash", "-c", update_cmd],
                    start_new_session=True,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
        except Exception as e:
            logger.error(f"API: Failed to start auto-update: {e}")

    threading.Thread(target=_run_update, daemon=True).start()
    return jsonify({"status": "success", "message": "Updating and rebooting..."})


@app.route("/api/stop-service", methods=["POST"])
def stop_service():
    """Cleanly stops OpenSurv streams and LightDM."""
    logger.info("API: Stopping OpenSurv service...")
    _enqueue_delayed_command("stop", delay=0.4)
    return jsonify({"status": "success", "message": "Stopping service..."})


@app.route("/api/next", methods=["POST"])
def next_screen():
    monitor_idx = _parse_monitor_index()
    _enqueue_command("next", {"monitor_index": monitor_idx}, wait=False)
    return jsonify({"status": "success"})


@app.route("/api/screen/<int:screen_index>", methods=["POST"])
def show_screen(screen_index):
    monitor_idx = _parse_monitor_index()
    _enqueue_command("force_screen", {"monitor_index": monitor_idx, "screen_index": screen_index}, wait=False)
    return jsonify({"status": "success"})


@app.route("/api/toggle-rotation", methods=["POST"])
def toggle_rotation():
    monitor_idx = _parse_monitor_index()
    _enqueue_command("toggle_rotation", {"monitor_index": monitor_idx}, wait=True, timeout=2.0)
    return jsonify({"status": "success"})


@app.route("/api/reload", methods=["POST"])
def reload_config():
    logger.info("API: Reloading configuration via clean service restart...")
    _enqueue_delayed_command("restart", delay=0.4)
    return jsonify({"status": "success", "message": "Reloading configuration..."})


@app.route("/api/schedule", methods=["GET", "POST"])
def schedule_endpoint():
    if request.method == "GET":
        return jsonify({
            "status": "success",
            "schedule": schedule_manager.get_status(num_monitors=len(screenmanagers)),
        })

    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"status": "error", "message": "Invalid JSON payload"}), 400

    try:
        schedule_manager.update_config(
            enabled=data.get("enabled"),
            manual_standby=data.get("manual_standby"),
            show_standby_message=data.get("show_standby_message"),
            allow_touch_override=data.get("allow_touch_override"),
            touch_override_timeout=data.get("touch_override_timeout"),
            rules=data.get("rules"),
        )
        _enqueue_command("apply_schedule", {"force": True}, wait=True, timeout=3.0)
        return jsonify({
            "status": "success",
            "schedule": schedule_manager.get_status(num_monitors=len(screenmanagers)),
        })
    except Exception as e:
        logger.error(f"API: Failed to update schedule: {e}")
        return jsonify({"status": "error", "message": str(e)}), 500


@app.route("/api/schedule/toggle", methods=["POST"])
def toggle_schedule():
    data = request.get_json(silent=True) or {}
    new_val = not schedule_manager.enabled if "enabled" not in data else bool(data.get("enabled"))
    schedule_manager.set_enabled(new_val)
    _enqueue_command("apply_schedule", {"force": True}, wait=True, timeout=3.0)
    return jsonify({
        "status": "success",
        "schedule": schedule_manager.get_status(num_monitors=len(screenmanagers)),
    })


@app.route("/api/display/standby", methods=["POST"])
def toggle_display_standby():
    data = request.get_json(silent=True) or {}
    new_standby = schedule_manager.manual_standby if "standby" not in data else bool(data.get("standby"))
    if (
        "standby" not in data
        and "show_standby_message" not in data
        and "allow_touch_override" not in data
        and "touch_override_timeout" not in data
    ):
        new_standby = not schedule_manager.manual_standby
    show_msg = data.get("show_standby_message")
    allow_touch = data.get("allow_touch_override")
    touch_timeout = data.get("touch_override_timeout")
    schedule_manager.update_config(
        manual_standby=new_standby,
        show_standby_message=show_msg,
        allow_touch_override=allow_touch,
        touch_override_timeout=touch_timeout,
    )
    _enqueue_command("apply_schedule", {"force": True}, wait=True, timeout=3.0)
    return jsonify({
        "status": "success",
        "schedule": schedule_manager.get_status(num_monitors=len(screenmanagers)),
    })


def _get_time_info(force_refresh=False):
    now_dt = datetime.datetime.now().astimezone()
    now_mono = time.monotonic()
    with _time_lock:
        cached = _time_meta_cache["data"]
        if force_refresh or cached is None or (now_mono - _time_meta_cache["ts"]) >= 15.0:
            tz_name = str(now_dt.tzinfo or "Local")
            ntp_enabled = None
            ntp_synced = None
            try:
                res = subprocess.run(
                    ["timedatectl", "show", "--property=Timezone", "--property=NTP", "--property=NTPSynchronized"],
                    capture_output=True,
                    text=True,
                    timeout=3,
                )
                if res.returncode == 0:
                    props = {}
                    for line in res.stdout.splitlines():
                        if "=" in line:
                            k, v = line.split("=", 1)
                            props[k.strip()] = v.strip()
                    if props.get("Timezone"):
                        tz_name = props["Timezone"]
                    if "NTP" in props:
                        ntp_enabled = props["NTP"].lower() == "yes"
                    if "NTPSynchronized" in props:
                        ntp_synced = props["NTPSynchronized"].lower() == "yes"
            except Exception:
                pass

            cached = {
                "timezone": tz_name,
                "ntp_enabled": ntp_enabled,
                "ntp_synchronized": ntp_synced,
            }
            _time_meta_cache["data"] = cached
            _time_meta_cache["ts"] = now_mono

    return {
        "time": now_dt.strftime("%I:%M:%S %p").lstrip("0"),
        "time_24": now_dt.strftime("%H:%M:%S"),
        "time_hm": now_dt.strftime("%I:%M %p").lstrip("0"),
        "date": now_dt.strftime("%Y-%m-%d"),
        "display": f"{now_dt.strftime('%a %b %d')}, {now_dt.strftime('%I:%M:%S %p').lstrip('0')}",
        "tz_abbr": now_dt.tzname() or "",
        "utc_offset": now_dt.strftime("%z"),
        "timezone": cached["timezone"],
        "ntp_enabled": cached["ntp_enabled"],
        "ntp_synchronized": cached["ntp_synchronized"],
    }


def _list_timezones():
    with _time_lock:
        if _time_meta_cache["timezones"] is not None:
            return _time_meta_cache["timezones"]

    zones = []
    try:
        res = subprocess.run(
            ["timedatectl", "list-timezones"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if res.returncode == 0 and res.stdout.strip():
            zones = [line.strip() for line in res.stdout.splitlines() if line.strip()]
    except Exception:
        pass

    if not zones:
        try:
            import zoneinfo
            zones = sorted(zoneinfo.available_timezones())
        except Exception:
            zones = ["UTC", "America/New_York", "America/Chicago", "America/Denver", "America/Los_Angeles", "Europe/London"]

    with _time_lock:
        _time_meta_cache["timezones"] = zones
    return zones


@app.route("/api/time", methods=["GET", "POST"])
def time_settings_endpoint():
    if request.method == "GET":
        return jsonify({
            "status": "success",
            "time_info": _get_time_info(force_refresh=True),
            "timezones": _list_timezones(),
        })

    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return jsonify({"status": "error", "message": "Invalid JSON payload"}), 400

    try:
        if "timezone" in data and data["timezone"]:
            tz = str(data["timezone"]).strip()
            valid_zones = _list_timezones()
            if not _TZ_NAME_RE.match(tz) or (valid_zones and tz not in valid_zones):
                return jsonify({"status": "error", "message": f"Invalid timezone: {tz}"}), 400
            res = subprocess.run(["sudo", "timedatectl", "set-timezone", tz], capture_output=True, text=True, timeout=5)
            if res.returncode != 0:
                return jsonify({"status": "error", "message": res.stderr.strip() or "Failed to set timezone"}), 500
            if hasattr(time, "tzset"):
                time.tzset()

        if "ntp_enabled" in data and data["ntp_enabled"] is not None:
            ntp_flag = "true" if bool(data["ntp_enabled"]) else "false"
            res = subprocess.run(["sudo", "timedatectl", "set-ntp", ntp_flag], capture_output=True, text=True, timeout=5)
            if res.returncode != 0:
                return jsonify({"status": "error", "message": res.stderr.strip() or "Failed to update NTP setting"}), 500

        if data.get("manual_time") and not bool(data.get("ntp_enabled", True)):
            mtime = str(data["manual_time"]).strip()
            if not _MANUAL_TIME_RE.match(mtime):
                return jsonify({"status": "error", "message": "Manual time must be YYYY-MM-DD HH:MM[:SS]"}), 400
            res = subprocess.run(["sudo", "timedatectl", "set-time", mtime], capture_output=True, text=True, timeout=5)
            if res.returncode != 0:
                return jsonify({"status": "error", "message": res.stderr.strip() or "Failed to set manual time"}), 500

        _enqueue_command("apply_schedule", {"force": False}, wait=False)
        return jsonify({
            "status": "success",
            "time_info": _get_time_info(force_refresh=True),
        })
    except Exception as e:
        logger.error(f"API: Failed to update time/NTP settings: {e}")
        return jsonify({"status": "error", "message": str(e)}), 500


def run_web_server():
    global _http_server
    # Suppress per-request Werkzeug access log spam to protect Raspberry Pi SD cards and keep logs readable
    logging.getLogger("werkzeug").setLevel(logging.WARNING)
    server = make_server("0.0.0.0", 5000, app, threaded=True)
    # Prevent port 5000 listening socket from leaking across os.execv() on service restart
    try:
        os.set_inheritable(server.socket.fileno(), False)
    except OSError:
        pass
    _http_server = server
    server.serve_forever()


def _stop_web_server():
    global _http_server
    server = _http_server
    _http_server = None
    if server is not None:
        try:
            server.shutdown()
        except Exception:
            pass
        try:
            server.server_close()
        except Exception:
            pass


# --- Main Application Logic ---

def _target_managers(monitor_index):
    if monitor_index is not None and 0 <= monitor_index < len(screenmanagers):
        return [screenmanagers[monitor_index]]
    return list(screenmanagers)


def apply_schedule_state(force=False):
    """Evaluate schedule rules and apply transitions to ScreenManagers on the main thread."""
    for idx, sm in enumerate(screenmanagers):
        desired = schedule_manager.evaluate_for_monitor(idx)
        deactivated = bool(desired["deactivated"])
        show_msg = bool(desired.get("show_standby_message", True))
        allow_touch = bool(desired.get("allow_touch_override", False))
        allowed = desired["allowed_screens"]
        allowed_key = tuple(allowed) if allowed else None
        state_key = (deactivated, show_msg if deactivated else False, allow_touch if deactivated else False, allowed_key)
        prev_key = _last_schedule_states.get(idx)
        if not force and prev_key == state_key:
            continue
        _last_schedule_states[idx] = state_key
        if deactivated:
            sm.set_allowed_screens(allowed)
            sm.deactivate(show_message=show_msg, allow_touch_override=allow_touch)
        else:
            sm.set_allowed_screens(allowed)
            if sm.is_deactivated:
                sm.reactivate()


def process_commands():
    """Execute queued API commands on the main thread (safe for Pygame & X11)."""
    while True:
        try:
            action, payload, done = command_queue.get_nowait()
        except queue.Empty:
            break

        try:
            monitor_idx = payload.get("monitor_index")
            if action == "next":
                for sm in _target_managers(monitor_idx):
                    sm.rotate_next()
            elif action == "toggle_rotation":
                for sm in _target_managers(monitor_idx):
                    sm.disable_autorotation = not sm.disable_autorotation
            elif action == "force_screen":
                screen_idx = payload.get("screen_index", 0)
                for sm in _target_managers(monitor_idx):
                    sm.force_show_screen(screen_idx)
            elif action == "apply_schedule":
                apply_schedule_state(force=bool(payload.get("force", False)))
            elif action == "restart":
                logger.info("MAIN: Executing clean restart...")
                _destroy_all_managers()
                _stop_web_server()
                os.execv(sys.executable, [sys.executable] + sys.argv)
            elif action == "stop":
                logger.info("MAIN: Executing clean service stop...")
                _destroy_all_managers()
                _stop_web_server()
                subprocess.Popen(["sudo", "systemctl", "stop", "lightdm"], start_new_session=True)
                sys.exit(0)
            elif action == "reboot":
                logger.info("MAIN: Executing clean host reboot...")
                _destroy_all_managers()
                _stop_web_server()
                subprocess.Popen(["sudo", "reboot"], start_new_session=True)
                sys.exit(0)
        except SystemExit:
            raise
        except Exception:
            logger.exception(f"MAIN: Error processing command '{action}'")
        finally:
            if done is not None:
                done.set()


def handle_input(background_drawinstance):
    event = background_drawinstance.check_input()
    if event is None:
        return

    if event == "end_event":
        cleanup_and_exit()
        return

    if isinstance(event, tuple) and len(event) == 2 and event[0] == "standby_enable_screen":
        screen_idx = event[1]
        for idx, sm in enumerate(screenmanagers):
            schedule_manager.set_touch_override(idx)
            sm.set_allowed_screens(None)
            if sm.is_deactivated:
                sm.reactivate(initial_screen_index=screen_idx)
            else:
                sm.force_show_screen(screen_idx)
            _last_schedule_states[idx] = (False, False, False, None)
        return

    for sm in screenmanagers:
        if event == "next_event":
            sm.rotate_next()
        elif event == "resume_rotation":
            sm.disable_autorotation = False
        elif event == "pause_rotation":
            sm.disable_autorotation = True
        elif isinstance(event, int):
            sm.force_show_screen(event)


def _destroy_all_managers():
    for sm in screenmanagers:
        try:
            sm.destroy()
        except Exception:
            logger.exception(f"MAIN: Error destroying {sm.name}")


def cleanup_and_exit():
    logger.info("MAIN: Shutting down...")
    _destroy_all_managers()
    _stop_web_server()
    sys.exit(0)


def sigterm_handler(_signo, _stack_frame):
    if shutdown_event.is_set():
        os._exit(1)
    shutdown_event.set()


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, sigterm_handler)
    signal.signal(signal.SIGINT, sigterm_handler)

    logger = setup_logging()
    logger.info(f"Starting OpenSurv PRO v{VERSION}")

    # Prime static system telemetry early
    _get_static_system_info()

    # Detect monitors first so startup splash matches primary display resolution
    monitors = get_monitors()
    logger.info(f"Detected {len(monitors)} monitor(s)")

    # Generate Dynamic Startup & Offline HDMI Telemetry Screens ONCE using shared network telemetry
    try:
        primary_res = monitors[0]["resolution"]
        disp_w = primary_res.get("width", 1920)
        disp_h = primary_res.get("height", 1080)
        net_details = get_network_details()

        splash_path = os.path.join(BASE_DIR, "images", "loading.png")
        conn_path = os.path.join(BASE_DIR, "images", "connecting.png")
        noconn_path = os.path.join(BASE_DIR, "images", "noconnectable.png")

        generate_splash_image(
            [splash_path, conn_path],
            version=f"v{VERSION}",
            width=disp_w,
            height=disp_h,
            status_badge="CONNECTING",
            status_message="Connecting camera streams and preparing display layout...",
            status_accent=(234, 179, 8),
            network_details=net_details,
        )
        generate_splash_image(
            noconn_path,
            version=f"v{VERSION}",
            width=disp_w,
            height=disp_h,
            status_badge="NO FEEDS",
            status_message="No camera streams reachable — retrying automatically in the background.",
            status_accent=(239, 68, 68),
            network_details=net_details,
        )
    except Exception as e:
        logger.warning(f"Could not generate dynamic startup splash: {e}")

    # Initialize ScreenManagers
    enable_caching = cfg.get("advanced", {}).get("enable_caching_next_screen", True)
    for i, monitor in enumerate(monitors):
        disable_pygame = (i != 0)
        sm = ScreenManager(f"manager_{i}", monitor, enable_caching, disable_pygame)
        screenmanagers.append(sm)

    # Start Web Server before bootstrap so the dashboard is reachable immediately while streams connect
    web_thread = threading.Thread(target=run_web_server, daemon=True)
    web_thread.start()
    logger.info("Web Dashboard started at http://0.0.0.0:5000")

    # Bootstrap all monitors (respecting initial schedule / standby state)
    for idx, sm in enumerate(screenmanagers):
        desired = schedule_manager.evaluate_for_monitor(idx)
        allowed = desired["allowed_screens"]
        deactivated = bool(desired["deactivated"])
        show_msg = bool(desired.get("show_standby_message", True))
        allow_touch = bool(desired.get("allow_touch_override", False))
        _last_schedule_states[idx] = (
            deactivated,
            show_msg if deactivated else False,
            allow_touch if deactivated else False,
            tuple(allowed) if allowed else None,
        )
        if allowed:
            sm.allowed_screens = list(allowed)
        if deactivated:
            sm.deactivate(show_message=show_msg, allow_touch_override=allow_touch)
        else:
            sm.bootstrap()

    # Main Loop (monotonic timers + responsive 150ms tick for keyboard & web API commands)
    interval_check = max(1, int(cfg.get("advanced", {}).get("interval_check_status", 20)))
    watchdog_interval = 2.0
    schedule_check_interval = 1.0
    focus_check_interval = 30.0
    last_health_check = time.monotonic()
    last_watchdog_check = time.monotonic()
    last_schedule_check = time.monotonic()
    last_focus_check = time.monotonic()

    while not shutdown_event.is_set():
        try:
            # 1. Process Web API commands safely on main thread
            process_commands()

            # 2. Process Keyboard Input
            if screenmanagers:
                handle_input(screenmanagers[0].get_background_drawinstance())

            # 3. Evaluate schedule rules (every 1s)
            now = time.monotonic()
            if now - last_schedule_check >= schedule_check_interval:
                last_schedule_check = now
                apply_schedule_state(force=False)

            # 4. Autorotation logic (no redundant update_active_screen right after rotate_next)
            for sm in screenmanagers:
                if not sm.is_deactivated and not sm.get_disable_autorotation():
                    if sm.get_active_screen_run_time() >= sm.get_active_screen_duration():
                        sm.rotate_next()

            # 5. Fast in-memory process watchdog (every 2s, zero network overhead)
            if now - last_watchdog_check >= watchdog_interval:
                last_watchdog_check = now
                for sm in screenmanagers:
                    sm.run_watchdogs_active_screen()

            # 5. Periodic Network Health Probe (every interval_check seconds)
            if now - last_health_check >= interval_check:
                last_health_check = now
                for sm in screenmanagers:
                    sm.update_active_screen()

            # 6. Low-frequency focus sanity check (replaces previous every-second wmctrl/xdotool fork storm)
            if now - last_focus_check >= focus_check_interval:
                last_focus_check = now
                if screenmanagers:
                    screenmanagers[0].focus_background_pygame()

            time.sleep(0.15)
        except (KeyboardInterrupt, SystemExit):
            break
        except Exception:
            logger.exception("MAIN LOOP ERROR (recovering on next tick)")
            time.sleep(1.0)

    cleanup_and_exit()
