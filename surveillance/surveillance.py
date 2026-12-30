#!/usr/bin/env python3
# Tonys OpenSurv Pro
# A modernization and fork of the original OpenSurv project (github.com/OpenSurv/OpenSurv)
# Licensed under GNU GPL v2.0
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

# Thread-safe command queue so all ScreenManager & Pygame actions run strictly on the main thread
command_queue = queue.Queue()
shutdown_event = threading.Event()
_http_server = None
_sysinfo_lock = threading.Lock()
_gui_update_lock = threading.Lock()
_sysinfo_cache = {"ts": 0.0, "data": {}}
_last_cpu_times_sample = None
_last_cpu_percent = 0.0
_gui_info_cache = None
_static_sysinfo = None

GUI_EDITOR_REPO_URL = "https://github.com/BigTonyTones/Tonys-OpenSurv-Gui-Editor.git"
GUI_EDITOR_RAW_SERVER_URL = "https://raw.githubusercontent.com/BigTonyTones/Tonys-OpenSurv-Gui-Editor/main/server.py"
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
            }
            _sysinfo_cache["ts"] = now
            _sysinfo_cache["data"] = data
            return dict(data)
        except Exception as e:
            logger.error(f"Error gathering system info: {e}")
            return dict(_sysinfo_cache["data"]) if _sysinfo_cache["data"] else {}


def _version_to_tuple(version_str):
    parts = re.findall(r"\d+", str(version_str).lstrip("vV"))
    if not parts:
        return (0, 0, 0)
    return tuple(int(p) for p in parts)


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
    """Check GitHub main branch for GUI Editor updates using git ls-remote + raw version lookup."""
    local_info = _get_local_gui_editor_info(force_refresh=True)
    result = {
        "installed": local_info["installed"],
        "local_version": local_info["local_version"],
        "local_commit": local_info["local_commit"],
        "remote_version": None,
        "remote_commit": None,
        "update_available": False,
    }
    if not local_info["installed"]:
        return result

    remote_sha = None
    try:
        res = subprocess.run(
            ["git", "ls-remote", "--heads", GUI_EDITOR_REPO_URL, "main"],
            capture_output=True,
            text=True,
            timeout=8,
        )
        if res.returncode == 0 and res.stdout.strip():
            remote_sha = res.stdout.strip().split()[0]
    except (subprocess.SubprocessError, FileNotFoundError, OSError) as e:
        logger.debug(f"GUI Editor git ls-remote failed: {e}")

    # Fallback to GitHub commits API if git ls-remote failed
    if not remote_sha:
        try:
            resp = requests.get(
                "https://api.github.com/repos/BigTonyTones/Tonys-OpenSurv-Gui-Editor/commits/main",
                headers={"Accept": "application/vnd.github+json", "User-Agent": "OpenSurvPro"},
                timeout=6,
            )
            if resp.status_code == 200:
                remote_sha = resp.json().get("sha")
        except Exception as e:
            logger.debug(f"GUI Editor GitHub API fallback failed: {e}")

    # Fetch remote VERSION constant from raw server.py (no API rate limit)
    try:
        resp = requests.get(f"{GUI_EDITOR_RAW_SERVER_URL}?t={int(time.time())}", timeout=5)
        if resp.status_code == 200:
            result["remote_version"] = _extract_version_from_text(resp.text[:4096])
    except Exception as e:
        logger.debug(f"GUI Editor remote version fetch failed: {e}")

    if not remote_sha and not result["remote_version"]:
        result["error"] = "Could not reach GUI Editor repository"
        return result

    if remote_sha:
        result["remote_commit"] = remote_sha[:7]
        local_full = local_info["local_commit_full"]
        if local_full and remote_sha != local_full:
            # Verify remote commit is not already an ancestor of local HEAD (avoids nagging if local is ahead)
            try:
                anc = subprocess.run(
                    [
                        "git",
                        "-c",
                        f"safe.directory={GUI_EDITOR_DIR}",
                        "-C",
                        GUI_EDITOR_DIR,
                        "merge-base",
                        "--is-ancestor",
                        remote_sha,
                        "HEAD",
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=5,
                )
                result["update_available"] = (anc.returncode != 0)
            except (subprocess.SubprocessError, FileNotFoundError, OSError):
                result["update_available"] = True
    elif result["remote_version"] and local_info["local_version"]:
        result["update_available"] = (
            _version_to_tuple(result["remote_version"]) > _version_to_tuple(local_info["local_version"])
        )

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
        repo_url = f"https://raw.githubusercontent.com/BigTonyTones/OpenSurvPro/main/version.txt?t={int(time.time())}"
        response = requests.get(repo_url, timeout=5)
        if response.status_code == 200:
            remote_version = response.text.strip()
            payload["remote"] = remote_version
            payload["update_available"] = _version_to_tuple(remote_version) > _version_to_tuple(local_version)
            return jsonify(payload)
        payload["error"] = f"Update server returned HTTP {response.status_code}"
        return jsonify(payload)
    except Exception as e:
        logger.error(f"Error checking for updates: {e}")
        payload["error"] = "Could not reach update server"
        return jsonify(payload)


@app.route("/api/check-gui-update")
def check_gui_update():
    return jsonify(_check_gui_editor_update())


@app.route("/api/apply-gui-update", methods=["POST"])
def apply_gui_update():
    """Updates Tonys OpenSurv GUI Editor from GitHub main and restarts it in place without rebooting."""
    server_py = os.path.join(GUI_EDITOR_DIR, "server.py")
    if not os.path.isdir(GUI_EDITOR_DIR) or not os.path.isfile(server_py):
        return jsonify({"status": "error", "message": "GUI Editor is not installed on this host."}), 400

    if not _gui_update_lock.acquire(blocking=False):
        return jsonify({"status": "error", "message": "GUI Editor update is already in progress."}), 409

    try:
        logger.info("API: Updating Tonys OpenSurv GUI Editor in place...")
        req_file = os.path.join(GUI_EDITOR_DIR, "requirements.txt")
        req_hash_before = _file_sha256(req_file)

        # Fetch latest main and hard-reset tracked files cleanly (handles prior zip-based GUI updates
        # or root-owned files written by Manager's built-in updater while preserving untracked backups).
        git_base = ["sudo", "git", "-c", f"safe.directory={GUI_EDITOR_DIR}", "-C", GUI_EDITOR_DIR]
        fetch = subprocess.run(
            git_base + ["fetch", "origin", "main"],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if fetch.returncode != 0:
            err_msg = (fetch.stderr or fetch.stdout or "git fetch failed").strip()
            logger.error(f"API: GUI Editor git fetch failed: {err_msg}")
            return jsonify({"status": "error", "message": f"Could not fetch latest release: {err_msg}"}), 500

        reset = subprocess.run(
            git_base + ["reset", "--hard", "origin/main"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if reset.returncode != 0:
            err_msg = (reset.stderr or reset.stdout or "git reset failed").strip()
            logger.error(f"API: GUI Editor git reset failed: {err_msg}")
            return jsonify({"status": "error", "message": f"Could not apply update: {err_msg}"}), 500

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
    """Pulls the latest code and runs the auto installer detached from LightDM's cgroup."""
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

    logger.info(f"API: Scheduling auto-update in {repo_path}")

    def _run_update():
        try:
            time.sleep(1)
            quoted_repo = shlex.quote(repo_path)
            update_cmd = f"cd {quoted_repo} && git pull && ./install.sh --auto"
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

    # Bootstrap all monitors (active screen comes live first, then next screen is pre-cached)
    for sm in screenmanagers:
        sm.bootstrap()

    # Main Loop (monotonic timers + responsive 150ms tick for keyboard & web API commands)
    interval_check = max(1, int(cfg.get("advanced", {}).get("interval_check_status", 20)))
    watchdog_interval = 2.0
    focus_check_interval = 30.0
    last_health_check = time.monotonic()
    last_watchdog_check = time.monotonic()
    last_focus_check = time.monotonic()

    while not shutdown_event.is_set():
        try:
            # 1. Process Web API commands safely on main thread
            process_commands()

            # 2. Process Keyboard Input
            if screenmanagers:
                handle_input(screenmanagers[0].get_background_drawinstance())

            # 3. Autorotation logic (no redundant update_active_screen right after rotate_next)
            for sm in screenmanagers:
                if not sm.get_disable_autorotation():
                    if sm.get_active_screen_run_time() >= sm.get_active_screen_duration():
                        sm.rotate_next()

            # 4. Fast in-memory process watchdog (every 2s, zero network overhead)
            now = time.monotonic()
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
