import base64
import functools
import logging
import os
import re
import shlex
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from urllib.parse import urlparse

from .util.config import BASE_DIR

logger = logging.getLogger('l_default')

SUPPORTED_SCHEMES = {"rtsp", "http", "https", "file", "rtmp"}
WMCTRL_TIMEOUT = 2


@functools.lru_cache(maxsize=1)
def _detect_hardware_decoding_args():
    """Detect optimal mpv VO and decoding flags once per process.

    Benchmarked on Raspberry Pi 4 (Debian 13 / mpv 0.40):
    - Default --vo=gpu picks Vulkan (x11vk + libplacebo + glslang), consuming ~3x more CPU
      and adding ~1s startup shader compilation per camera.
    - --vo=gpu --gpu-context=x11egl with fast bilinear scaling and 2-thread NEON software decode
      cuts steady-state CPU from ~14.5% to ~5.0% per stream and avoids v4l2m2m hardware decoder
      instance limits/stalls across multi-camera grids.
    """
    try:
        model_paths = ["/proc/device-tree/model", "/sys/firmware/devicetree/base/model"]
        for path in model_paths:
            if os.path.exists(path):
                with open(path, "r", encoding="utf-8", errors="replace") as f:
                    model = f.read().lower()
                    if "raspberry pi" in model:
                        return (
                            "--vo=gpu",
                            "--gpu-context=x11egl",
                            "--hwdec=no",
                            "--vd-lavc-threads=2",
                            "--vd-lavc-fast",
                            "--scale=bilinear",
                            "--dscale=bilinear",
                            "--cscale=bilinear",
                            "--dither-depth=no",
                            "--correct-downscaling=no",
                        )
    except Exception:
        pass
    return ("--hwdec=auto-safe", "--vd-lavc-threads=2", "--vd-lavc-fast")


def get_wmctrl_window_titles():
    """Return a set of exact window titles currently managed by X11/wmctrl."""
    try:
        result = subprocess.run(
            ["wmctrl", "-l"],
            capture_output=True,
            text=True,
            timeout=WMCTRL_TIMEOUT,
        )
        if result.returncode != 0:
            return set()
        titles = set()
        for line in result.stdout.splitlines():
            parts = line.split(None, 3)
            if len(parts) == 4:
                titles.add(parts[3].strip())
        return titles
    except (subprocess.SubprocessError, FileNotFoundError, OSError) as e:
        logger.debug(f"wmctrl -l failed: {e}")
        return set()


class Stream:
    """This class makes a stream an object"""

    def __init__(self, name, stream, background_drawinstance, xdisplay_id, monitor_number, monitor_x_offset, monitor_y_offset):
        self.name = name
        self.worker = None
        self.stream_started = False
        self.hidden = True
        self.coordinates = None
        self.rotate90 = False
        self.xdisplay_id = xdisplay_id
        self.monitor_number = monitor_number
        self.monitor_x_offset = monitor_x_offset
        self.monitor_y_offset = monitor_y_offset
        self.background_drawinstance = background_drawinstance
        self.streamprocess = None
        self.mpv_video_rotate = 0
        self._consecutive_probe_failures = 0
        self._next_probe_at = 0.0

        # This option overrides any other coordinates passed to this stream
        self.force_coordinates = stream.get("force_coordinates") or False
        self.freeform_advanced_mpv_options = stream.get("freeform_advanced_mpv_options") or ""
        raw_init_timeout = stream.get("timeout_waiting_for_init_stream")
        self.timeout_waiting_for_init_stream = float(raw_init_timeout) if raw_init_timeout is not None else 12.0
        raw_probe_timeout = stream.get("probe_timeout")
        self.probe_timeout = float(raw_probe_timeout) if raw_probe_timeout is not None else 3.0
        raw_max_fail = stream.get("max_running_probe_failures")
        self.max_running_probe_failures = max(1, int(raw_max_fail)) if raw_max_fail is not None else 3
        self.imageurl = bool(stream.get("imageurl", False))
        self.url = str(stream.get("url", "")).strip()
        self.enableaudio = bool(stream.get("enableaudio", False))
        self.showontop = bool(stream.get("showontop", False))

        if self.imageurl and self.showontop:
            logger.error(f"Stream: {self.name} is an imageurl which does not support showontop")

        self.mpv_extra_options = self.freeform_advanced_mpv_options.strip()
        self.mpv_loop = ""
        self.parsed = urlparse(self.url)
        try:
            self.port = self.parsed.port
        except ValueError:
            self.port = None
        self.scheme = (self.parsed.scheme or "").lower()
        self.hostname = self.parsed.hostname
        self.obfuscated_credentials_url = self._manipulate_credentials_in_url("obfuscate")
        self.supported_scheme = self.scheme in SUPPORTED_SCHEMES

        # Handle RTSP default port and DESCRIBE/OPTIONS probe payloads
        if self.scheme == "rtsp":
            if self.port is None:
                self.port = 554
            clean_rtsp_url = self._manipulate_credentials_in_url("remove")
            self.rtsp_describe_cmd = (
                f"DESCRIBE {clean_rtsp_url} RTSP/1.0\r\n"
                "CSeq: 1\r\n"
                "User-Agent: opensurv\r\n"
                "Accept: application/sdp\r\n\r\n"
            )
            self.rtsp_options_cmd = (
                f"OPTIONS {clean_rtsp_url} RTSP/1.0\r\n"
                "CSeq: 1\r\n"
                "User-Agent: opensurv\r\n"
                "Accept: application/sdp\r\n\r\n"
            )

        if self.scheme == "file":
            self.mpv_loop = "--loop"

        if not self.supported_scheme:
            logger.error(
                f"Stream: {self.name} Scheme '{self.scheme}' in {self.obfuscated_credentials_url} "
                "is not supported; stream will be marked unconnectable."
            )

        logger.debug(
            f"Stream: {self.name} object initialised with url={self.obfuscated_credentials_url}, "
            f"imageurl={self.imageurl}, display={self.xdisplay_id}"
        )

    def is_imageurl(self):
        """Returns true if this stream is an imageurl"""
        return self.imageurl

    def _manipulate_credentials_in_url(self, action):
        """
        Depending on action:
        "obfuscate": hides credentials in log messages
        "remove": strips credentials for the RTSP OPTIONS probe
        """
        if self.parsed.password is not None or self.parsed.username is not None:
            host_info = self.parsed.netloc.rpartition('@')[-1]
            if action == "obfuscate":
                obfuscated = self.parsed._replace(netloc=f'<hidden_username>:<hidden_password>@{host_info}')
                return obfuscated.geturl()
            elif action == "remove":
                no_credentials = self.parsed._replace(netloc=host_info)
                return no_credentials.geturl()
        return self.url

    def _urllib2open_wrapper(self):
        """Handles HTTP/HTTPS basic auth embedded inside URL."""
        headers = {'User-Agent': 'Mozilla/5.0'}
        if self.parsed.password is not None and self.parsed.username is not None:
            host_info = self.parsed.netloc.rpartition('@')[-1]
            strippedcreds_url = self.parsed._replace(netloc=host_info)
            req = urllib.request.Request(strippedcreds_url.geturl(), None, headers)
            cred = f'{self.parsed.username}:{self.parsed.password}'
            base64string = base64.b64encode(cred.encode('utf-8')).decode('ascii')
            req.add_header("Authorization", f"Basic {base64string}")
            return urllib.request.urlopen(req, timeout=self.probe_timeout)
        req = urllib.request.Request(self.url, None, headers)
        return urllib.request.urlopen(req, timeout=self.probe_timeout)

    def reset_probe_backoff(self):
        """Clear offline probe backoff timer so the next connectivity check probes immediately."""
        self._next_probe_at = 0.0

    def _record_probe_result(self, ok, error_msg=None):
        """Track probe state with running-stream hysteresis, offline backoff, and throttled logging."""
        if ok:
            if self._consecutive_probe_failures > 0:
                logger.info(
                    f"Stream: {self.name} {self.obfuscated_credentials_url} recovered "
                    f"after {self._consecutive_probe_failures} failed probe(s)"
                )
            self._consecutive_probe_failures = 0
            self._next_probe_at = 0.0
            return True

        self._consecutive_probe_failures += 1

        # Hysteresis: do not kill an actively running player on a single transient NVR/network blip
        if self.is_running() and self._consecutive_probe_failures < self.max_running_probe_failures:
            logger.warning(
                f"Stream: is_connectable: {self.name} transient probe miss "
                f"({self._consecutive_probe_failures}/{self.max_running_probe_failures}); "
                f"keeping live stream running ({error_msg})"
            )
            return True

        # Exponential backoff for persistently offline streams to reduce NVR load & main-loop stalls
        if not self.is_running():
            if self._consecutive_probe_failures >= 9:
                backoff = 60.0
            elif self._consecutive_probe_failures >= 4:
                backoff = 30.0
            else:
                backoff = 0.0
            self._next_probe_at = (time.monotonic() + backoff) if backoff > 0 else 0.0
        else:
            # Transitioning a running stream offline after exhausting hysteresis retries
            self._next_probe_at = 0.0

        if (
            self._consecutive_probe_failures == 1
            or self._consecutive_probe_failures == self.max_running_probe_failures
            or self._consecutive_probe_failures % 10 == 0
        ):
            suffix = f" (still offline, {self._consecutive_probe_failures} probes)" if self._consecutive_probe_failures > 1 else ""
            logger.error(f"Stream: is_connectable: {self.name} {self.obfuscated_credentials_url} {error_msg}{suffix}")
        else:
            logger.debug(f"Stream: is_connectable: {self.name} {self.obfuscated_credentials_url} {error_msg}")
        return False

    def is_connectable(self):
        if not self.supported_scheme:
            return False

        # Honor exponential backoff for streams that are already known offline and not running
        if not self.is_running() and self._next_probe_at > 0.0 and time.monotonic() < self._next_probe_at:
            return False

        if self.scheme == "rtmp":
            try:
                subprocess.check_output(
                    ['/usr/bin/ffprobe', '-v', 'quiet', '-print_format', 'flat', '-show_error', self.url],
                    text=True,
                    timeout=self.probe_timeout,
                    stderr=subprocess.STDOUT,
                )
                return self._record_probe_result(True)
            except subprocess.TimeoutExpired:
                return self._record_probe_result(
                    False,
                    f"Not Connectable (ffprobe timed out, try increasing probe_timeout), configured timeout: {self.probe_timeout}",
                )
            except subprocess.CalledProcessError as e:
                raw_out = getattr(e, 'output', None) or str(e)
                erroroutput_newlinesremoved = str(raw_out).replace('\n', ' ').strip()
                return self._record_probe_result(
                    False,
                    f"Not Connectable ({erroroutput_newlinesremoved}), configured timeout: {self.probe_timeout}",
                )
            except Exception as e:
                return self._record_probe_result(
                    False,
                    f"Not Connectable ({e!r}), configured timeout: {self.probe_timeout}",
                )

        if self.scheme == "rtsp":
            if not self.hostname or not self.port:
                return self._record_probe_result(False, "Invalid RTSP host/port")

            def _rtsp_probe(cmd_str):
                with socket.create_connection((self.hostname, self.port), timeout=self.probe_timeout) as s:
                    s.settimeout(self.probe_timeout)
                    s.sendall(cmd_str.encode('utf-8'))
                    return s.recv(4096)

            try:
                # Use DESCRIBE first so multi-camera RTSP proxies (UniFi Protect, MediaMTX, go2rtc)
                # verify this specific stream path is live instead of returning a generic 200 OK.
                rtsp_response = _rtsp_probe(self.rtsp_describe_cmd)
            except Exception as e:
                return self._record_probe_result(
                    False,
                    f"Not Connectable (RTSP DESCRIBE failed), configured timeout: {self.probe_timeout} {e!r}",
                )

            if not rtsp_response:
                return self._record_probe_result(
                    False,
                    "Not Connectable (RTSP server closed connection with no response)",
                )

            lines = rtsp_response.decode('utf-8', errors='replace').splitlines()
            first_line = lines[0] if lines else ""
            match = re.match(r"RTSP/\d+\.\d+\s+(\d{3})", first_line)
            if not match:
                return self._record_probe_result(
                    False,
                    f"Not Connectable (invalid RTSP response: {first_line!r})",
                )

            status_code = int(match.group(1))
            # 200 OK = stream ready; 401 Unauthorized = valid RTSP stream requiring Digest/Basic auth
            if status_code in (200, 401):
                logger.debug(f"Stream: is_connectable: {self.name} {self.obfuscated_credentials_url} Connectable (RTSP {status_code})")
                return self._record_probe_result(True)

            # Fallback to OPTIONS only if a legacy server explicitly does not support DESCRIBE
            if status_code in (405, 501):
                try:
                    opt_resp = _rtsp_probe(self.rtsp_options_cmd)
                    opt_lines = opt_resp.decode('utf-8', errors='replace').splitlines() if opt_resp else []
                    if opt_lines and re.match(r"RTSP/\d+\.\d+\s+(?:200|401)", opt_lines[0]):
                        logger.debug(f"Stream: is_connectable: {self.name} Connectable via OPTIONS fallback")
                        return self._record_probe_result(True)
                except Exception:
                    pass

            return self._record_probe_result(False, f"Not Connectable (RTSP {status_code}: {first_line})")

        if self.scheme in ("http", "https"):
            try:
                with self._urllib2open_wrapper() as connection:
                    status_code = connection.getcode()
                    if status_code == 200:
                        logger.debug(f"Stream: is_connectable: {self.name} {self.obfuscated_credentials_url} Connectable")
                        return self._record_probe_result(True)
                    return self._record_probe_result(False, f"Not Connectable (http response code: {status_code})")
            except urllib.error.URLError as e:
                return self._record_probe_result(False, f"Not Connectable (URLError), {e!r}")
            except socket.timeout as e:
                return self._record_probe_result(
                    False,
                    f"Not Connectable (failed socket connect, configured timeout: {self.probe_timeout}), {e!r}",
                )
            except Exception as e:
                return self._record_probe_result(False, f"Not Connectable ({e!r})")

        if self.scheme == "file":
            file_path = urllib.parse.unquote(self.parsed.path)
            if os.path.isfile(file_path):
                logger.debug(f"Stream: is_connectable: {self.name} {file_path} file found")
                return self._record_probe_result(True)
            return self._record_probe_result(False, f"file not found: {file_path}")

        return False

    def calculate_field_geometry(self):
        self.normal_fieldwidth = int(self.coordinates[2] - self.coordinates[0])
        self.normal_fieldheight = int(self.coordinates[3] - self.coordinates[1])

    def show_status(self, refresh=True):
        if not self.hidden and self.coordinates is not None:
            self.calculate_field_geometry()
            self.background_drawinstance.placeholder(
                self.coordinates[0],
                self.coordinates[1],
                self.normal_fieldwidth,
                self.normal_fieldheight,
                "images/connecting.png",
                self.rotate90,
                refresh=refresh,
            )

    def _run_wmctrl_state(self, state_action):
        try:
            subprocess.run(
                ['wmctrl', '-F', '-r', self.name, '-b', state_action],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=WMCTRL_TIMEOUT,
            )
        except (subprocess.SubprocessError, FileNotFoundError, OSError) as e:
            logger.debug(f"Stream: {self.name}: wmctrl {state_action} failed: {e}")

    def hide(self):
        """This function is needed for internal caching handling"""
        logger.debug(f"Stream: {self.name}: hide stream")
        self.hidden = True
        if self.showontop:
            self._run_wmctrl_state('remove,above')
        self._run_wmctrl_state('add,hidden')

    def unhide(self, draw_status=True, refresh=True):
        """This function is needed for internal caching handling"""
        logger.debug(f"Stream: {self.name}: unhide stream")
        self.hidden = False
        if draw_status:
            self.show_status(refresh=refresh)
        self._run_wmctrl_state('remove,hidden')
        if self.showontop:
            self._run_wmctrl_state('add,above')

    def _show_on_top(self):
        """This is toggle set by user config"""
        logger.debug(f"Stream: {self.name}: show stream on top")
        self.unhide(draw_status=False)

    def _get_aspect_ratio_from_coordinates(self):
        """Returns the aspect ratio extracted from the coordinates so video fills the window."""
        width = max(1, int(self.coordinates[2] - self.coordinates[0]))
        height = max(1, int(self.coordinates[3] - self.coordinates[1]))
        if self.rotate90:
            return f"{height}:{width}"
        return f"{width}:{height}"

    def _convert_to_mpv_coordinates(self):
        """Convert [x1, y1, x2, y2] coordinates to mpv geometry '<width>x<height>+<x>+<y>'."""
        width = max(1, int(self.coordinates[2] - self.coordinates[0]))
        height = max(1, int(self.coordinates[3] - self.coordinates[1]))
        x = int(self.coordinates[0])
        y = int(self.coordinates[1])
        return f"{width}x{height}+{x}+{y}"

    def _construct_audio_argument(self):
        if not self.enableaudio:
            return "--no-audio"
        return ""

    def _get_hardware_decoding_args(self):
        return list(_detect_hardware_decoding_args())

    def _build_command_args(self):
        """Construct the process argv list safely without string-quoting URLs."""
        if self.imageurl:
            viewer_script = os.path.join(BASE_DIR, "core", "util", "image_viewer.py")
            return [
                sys.executable,
                viewer_script,
                str(int(self.coordinates[0])),
                str(int(self.coordinates[1])),
                str(int(self.coordinates[2])),
                str(int(self.coordinates[3])),
                str(int(self.monitor_x_offset)),
                str(int(self.monitor_y_offset)),
                self.url,
                self.name,
                str(int(self.rotate90)),
            ]

        args = [
            "/usr/bin/mpv",
            f"--video-aspect-override={self._get_aspect_ratio_from_coordinates()}",
            f"--title={self.name}",
            "--no-border",
            f"--video-rotate={self.mpv_video_rotate}",
            f"--window-minimized={'yes' if self.hidden else 'no'}",
            "--no-input-default-bindings",
            "--no-input-builtin-bindings",
            "--no-osc",
            "--load-scripts=no",
            "--no-ytdl",
            "--no-terminal",
            "--cursor-autohide=always",
            f"--screen={self.monitor_number}",
            f"--geometry={self._convert_to_mpv_coordinates()}",
            "--framedrop=decoder+vo",
            "--msg-level=all=fatal",
        ]

        if self.showontop and not self.hidden:
            args.append("--ontop")

        if self.scheme == "file":
            args.append("--loop")
        else:
            args.extend([
                "--loop-playlist=inf",
                "--rtsp-transport=tcp",
                "--network-timeout=10",
            ])
            if self.enableaudio:
                # Audio-enabled live streams need a small bounded buffer for smooth A/V sync
                # Cap seekback buffer to 1MiB (default 50MiB wastes RAM on live streams)
                args.extend([
                    "--cache=yes",
                    "--demuxer-readahead-secs=0.5",
                    "--demuxer-max-bytes=8MiB",
                    "--demuxer-max-back-bytes=1MiB",
                    "--video-sync=audio",
                    "--audio-buffer=0.25",
                    "--demuxer-lavf-o=timeout=10000000",
                ])
            else:
                # Video-only live streams display each decoded frame immediately with zero cumulative lag
                args.extend([
                    "--profile=low-latency",
                    "--untimed",
                    "--cache=no",
                    "--demuxer-lavf-o=fflags=+nobuffer+discardcorrupt,timeout=10000000",
                ])

        args.extend(self._get_hardware_decoding_args())
        audio_arg = self._construct_audio_argument()
        if audio_arg:
            args.append(audio_arg)
        if self.mpv_extra_options:
            try:
                args.extend(shlex.split(self.mpv_extra_options))
            except ValueError as e:
                logger.error(f"Stream: {self.name}: invalid freeform_advanced_mpv_options ({e}); ignoring")
        args.append("--")
        args.append(self.url)
        return args

    def _wait_for_window_to_be_initialized(self):
        """Waits until wmctrl sees the exact window title so follow-up wmctrl commands succeed."""
        logger.debug(f"Stream: {self.name}: _wait_for_window_to_be_initialized")
        deadline = time.monotonic() + self.timeout_waiting_for_init_stream
        while time.monotonic() < deadline:
            if self.streamprocess is not None and self.streamprocess.poll() is not None:
                logger.error(f"Stream: {self.name}: process exited prematurely while waiting for window")
                return False
            if self.name in get_wmctrl_window_titles():
                logger.debug(f"Stream: {self.name}: window found")
                return True
            time.sleep(0.15)

        logger.error(
            f"Stream: {self.name}: _wait_for_window_to_be_initialized, "
            f"window not found within {self.timeout_waiting_for_init_stream}s. Stopping attempt"
        )
        return False

    def finalize_window_state(self):
        """Apply final window visibility and stacking after window initialization."""
        if not self.hidden:
            if self.showontop:
                logger.debug(f"Stream: {self.name}: showing on top")
                self._show_on_top()
            else:
                logger.debug(f"Stream: {self.name}: unhiding")
                self.unhide(draw_status=False)
        else:
            logger.debug(f"Stream: {self.name}: hiding")
            self.hide()

    def run_stream_watchdog(self):
        """Checks if the process is still alive and attempts to restart it if dead. Returns True if restarted."""
        logger.debug(f"Stream: {self.name}: run_stream_watchdog: Checking stream process")
        if self.stream_started:
            if self.streamprocess is None or self.streamprocess.poll() is not None:
                logger.error(f"Stream: {self.name}: run_stream_watchdog: process stopped, restarting")
                self.restart_stream()
                return True
            logger.debug(f"Stream: {self.name}: run_stream_watchdog: OK is responding")
        else:
            logger.debug(f"Stream: {self.name}: run_stream_watchdog: was instructed to be stopped, not running watchdog")
        return False

    def launch_stream(self, coordinates, hidden, rotate90):
        """Starts the mpv or image_viewer process without waiting for the window to appear."""
        self.rotate90 = bool(rotate90)
        self.mpv_video_rotate = 90 if self.rotate90 else 0

        self.hidden = bool(hidden)
        if self.force_coordinates:
            logger.debug(f"Stream: {self.name}: launch_stream: uses force_coordinates {self.force_coordinates}")
            self.coordinates = self.force_coordinates
        else:
            self.coordinates = coordinates

        logger.debug(f"Stream: {self.name}: launch_stream")
        self.show_status()

        self.command_line_shlex = self._build_command_args()
        # Log command with obfuscated URL so credentials never leak to logs
        safe_cmd = [self.obfuscated_credentials_url if arg == self.url else arg for arg in self.command_line_shlex]
        logger.debug(f"Stream: {self.name}: launch_stream: {safe_cmd}")

        self.env_with_display = os.environ.copy()
        self.env_with_display['DISPLAY'] = str(self.xdisplay_id)
        try:
            self.streamprocess = subprocess.Popen(
                self.command_line_shlex,
                start_new_session=True,
                stdin=subprocess.DEVNULL,
                env=self.env_with_display,
            )
            self.stream_started = True
        except OSError as e:
            logger.error(f"Stream: {self.name}: failed to launch process: {e}")
            self.streamprocess = None
            self.stream_started = False

    def wait_for_init(self):
        """Waits for the window to be initialized after launching."""
        if not self.stream_started:
            return
        self._wait_for_window_to_be_initialized()
        self.finalize_window_state()

    def start_stream(self, coordinates, hidden, rotate90):
        """Legacy synchronous start method."""
        self.launch_stream(coordinates, hidden, rotate90)
        self.wait_for_init()

    def restart_stream(self):
        self.stop_stream()
        self.start_stream(self.coordinates, self.hidden, self.rotate90)

    def _signal_process_group(self, proc, sig):
        try:
            os.killpg(os.getpgid(proc.pid), sig)
        except ProcessLookupError:
            logger.debug(f"Stream: {self.name}: process group already gone")
        except (PermissionError, OSError, AttributeError):
            try:
                if sig == getattr(signal, "SIGTERM", 15):
                    proc.terminate()
                else:
                    proc.kill()
            except OSError:
                pass

    def stop_stream(self, graceful_timeout=1.5):
        logger.debug(f"Stream: {self.name}: stop_stream")
        proc = self.streamprocess
        self.streamprocess = None
        self.stream_started = False

        if proc is not None:
            if proc.poll() is None:
                # Send SIGTERM first so mpv sends RTSP TEARDOWN and releases EGL cleanly
                self._signal_process_group(proc, signal.SIGTERM)
                try:
                    proc.wait(timeout=graceful_timeout)
                    return
                except subprocess.TimeoutExpired:
                    logger.debug(f"Stream: {self.name}: SIGTERM timed out, sending SIGKILL")
                    self._signal_process_group(proc, signal.SIGKILL)
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                logger.warning(f"Stream: {self.name}: stop_stream: timed out waiting for process exit")

    def is_running(self):
        """Returns True if the stream's backing process is currently alive."""
        return bool(self.stream_started and self.streamprocess is not None and self.streamprocess.poll() is None)

    def get_status(self):
        """Returns the status of the stream for API reporting."""
        return {
            "name": self.name,
            "url": self.obfuscated_credentials_url,
            "online": self.is_running(),
            "is_image": self.imageurl,
            "hidden": self.hidden,
        }

