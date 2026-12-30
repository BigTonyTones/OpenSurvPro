import collections
import logging
import math
import time
from concurrent.futures import ThreadPoolExecutor

from .Stream import Stream, get_wmctrl_window_titles

logger = logging.getLogger('l_default')


class Screen:
    """This class creates and handles camera stream objects and their layout."""

    def __init__(self, screenname, screen_cfg, monitor, background_drawinstance):
        self.xdisplay_id = monitor["xdisplay_id"]
        self.monitor_number = monitor["monitor_number"]
        # Offsets for when on extended monitor
        self.monitor_x_offset = monitor["x_offset"]
        self.monitor_y_offset = monitor["y_offset"]
        # Screens by default start hidden
        self.hidden_state = True
        self.disable_probing_for_all_streams = bool(screen_cfg.get('disable_probing_for_all_streams', False))
        raw_cols = screen_cfg.get('nr_of_columns')
        self.nr_of_columns = max(1, int(raw_cols)) if raw_cols is not None else 2
        self.rotate90 = bool(screen_cfg.get('rotate90', False))
        self.name = screenname
        self.screen_cfg = screen_cfg
        self.streams_cfg = screen_cfg.get("streams") or []
        raw_duration = screen_cfg.get('duration')
        self.duration = int(raw_duration) if raw_duration is not None else 30
        logger.debug(f"Screen: {self.name} duration from config is: {self.duration}")
        self.background_drawinstance = background_drawinstance
        self.first_run = True
        self.start_of_active_time = None
        self.connectable_streams = []
        self.previous_connectable_streams = []
        self.streams_to_draw = []
        self.streams_to_stop = []
        self.placeholders_metadata = []
        self._drawn_once = False

        # Sets internal variable resolution
        self.resolution_width = int(monitor["resolution"]["width"])
        self.resolution_height = int(monitor["resolution"]["height"])
        self._init_streams()

    def has_image_url(self):
        """Returns True if this screen has at least one stream that is an imageurl."""
        for stream in self.all_streams:
            if stream.is_imageurl():
                logger.debug(f"Screen: {self.name} has_image_url: detected {stream.name}")
                return True
        return False

    def _init_streams(self):
        """Instantiate stream objects and put them in a list."""
        self.all_streams = []
        for counter, stream_cfg in enumerate(self.streams_cfg, start=1):
            stream_name = f"{self.name}_stream{counter}"
            stream = Stream(
                stream_name,
                stream_cfg,
                self.background_drawinstance,
                self.xdisplay_id,
                self.monitor_number,
                self.monitor_x_offset,
                self.monitor_y_offset,
            )
            self.all_streams.append(stream)

    def update_connectable_streams(self, skip=False):
        """Filters camera streams into a list of connectable streams in parallel."""
        if not self.all_streams:
            self.connectable_streams = []
        elif skip:
            logger.debug(f"Screen: {self.name} Skipping connectivity checks (skip={skip})")
            if self.first_run:
                logger.debug(f"Screen: {self.name} first run")
                self.connectable_streams = list(self.all_streams)
                self.first_run = False
            else:
                self.connectable_streams = list(self.previous_connectable_streams)
        else:
            logger.debug(f"Screen: Start parallel polling connectivity for screen: {self.name}")
            self.connectable_streams = []
            max_workers = min(len(self.all_streams), 16)
            with ThreadPoolExecutor(max_workers=max_workers) as executor:
                results = list(executor.map(lambda s: (s, s.is_connectable()), self.all_streams))

            for stream, is_conn in results:
                if is_conn:
                    self.connectable_streams.append(stream)

        self.streams_to_draw = list(self.connectable_streams)
        self.streams_to_stop = list(self.previous_connectable_streams)

    def _wait_for_streams_init(self, streams):
        """Batch-poll wmctrl -l for all launched streams in parallel so slow streams don't block fast ones."""
        now = time.monotonic()
        pending = {}
        for stream in streams:
            if stream.stream_started:
                pending[stream.name] = (stream, now + stream.timeout_waiting_for_init_stream)

        if not pending:
            return

        logger.debug(f"Screen: {self.name} Waiting for {len(pending)} stream window(s) to initialize...")
        while pending:
            titles = get_wmctrl_window_titles()
            now = time.monotonic()
            ready_names = []

            for name, (stream, deadline) in list(pending.items()):
                if name in titles:
                    logger.debug(f"Stream: {name}: window found")
                    ready_names.append(name)
                elif stream.streamprocess is not None and stream.streamprocess.poll() is not None:
                    logger.error(f"Stream: {name}: process exited prematurely while waiting for window")
                    del pending[name]
                elif now >= deadline:
                    logger.error(
                        f"Stream: {name}: window not found within {stream.timeout_waiting_for_init_stream}s. Stopping attempt"
                    )
                    stream.finalize_window_state()
                    del pending[name]

            # Finalize normal streams first, then showontop overlays so PiP stacks properly
            if ready_names:
                normal_ready = [pending[n][0] for n in ready_names if not pending[n][0].showontop]
                top_ready = [pending[n][0] for n in ready_names if pending[n][0].showontop]
                for stream in normal_ready + top_ready:
                    stream.finalize_window_state()
                for n in ready_names:
                    del pending[n]

            if pending:
                time.sleep(0.15)

    def run_screen_watchdogs(self):
        """Check running streams on this screen and restart any dead ones. Returns True if any restarted."""
        logger.debug(f"Screen: {self.name}: run_screen_watchdogs")
        restarted = []
        for stream in self.connectable_streams:
            if stream.stream_started and (stream.streamprocess is None or stream.streamprocess.poll() is not None):
                logger.error(f"Stream: {stream.name}: watchdog detected stopped process, restarting")
                stream.stop_stream()
                if stream.coordinates is not None:
                    stream.launch_stream(stream.coordinates, stream.hidden, stream.rotate90)
                    restarted.append(stream)
        if restarted:
            self._wait_for_streams_init(restarted)
            return True
        return False

    def hide_all_streams(self):
        logger.debug(f"Screen: {self.name}: hide_all_streams")
        for stream in self.connectable_streams:
            stream.hide()
        self.hidden_state = True

    def unhide_all_streams(self):
        logger.debug(f"Screen: {self.name}: unhide_all_streams")
        self.hidden_state = False
        # Unhide normal windows first, then showontop overlays so PiP stays on top
        normal_streams = [s for s in self.connectable_streams if not s.showontop]
        top_streams = [s for s in self.connectable_streams if s.showontop]
        for stream in normal_streams + top_streams:
            stream.unhide(draw_status=not stream.is_running(), refresh=False)
        self.draw_all_placeholders()

    def draw_all_placeholders(self):
        logger.debug(f"Screen: {self.name}: draw_all_placeholders")
        for meta in self.placeholders_metadata:
            self.background_drawinstance.placeholder(
                meta['absposx'],
                meta['absposy'],
                meta['width'],
                meta['height'],
                meta['background_img_path'],
                self.rotate90,
                refresh=False,
            )
        self.background_drawinstance.refresh()

    def destroy(self):
        logger.debug(f"Screen: {self.name}: Destroying screen")
        # Signal SIGTERM to all running streams in parallel first so mpv sends RTSP TEARDOWN quickly
        import signal as _sig
        running = []
        for stream in self.all_streams:
            stream.reset_probe_backoff()
            proc = stream.streamprocess
            if proc is not None and proc.poll() is None:
                stream._signal_process_group(proc, _sig.SIGTERM)
                running.append(stream)
        if running:
            deadline = time.monotonic() + 1.5
            while running and time.monotonic() < deadline:
                running = [s for s in running if s.streamprocess is not None and s.streamprocess.poll() is None]
                if running:
                    time.sleep(0.05)
        for stream in self.all_streams:
            if stream.streamprocess is not None or stream.stream_started:
                stream.stop_stream(graceful_timeout=0.1)

        # Reset vars for next iteration of this screen; object stays in memory
        self.previous_connectable_streams = []
        self.connectable_streams = []
        self.streams_to_draw = []
        self.streams_to_stop = []
        self.placeholders_metadata = []
        self.first_run = True
        self.hidden_state = True
        self.start_of_active_time = None
        self._drawn_once = False

    def reset_active_timer(self):
        logger.debug(f"Screen: {self.name}: reset_active_timer")
        self.start_of_active_time = time.monotonic()

    def get_rotate90(self):
        return self.rotate90

    def get_active_run_time(self):
        """Returns how long the screen has been active in seconds (monotonic, NTP-safe)."""
        if self.start_of_active_time is None:
            return 0
        active_run_time = max(0, int(round(time.monotonic() - self.start_of_active_time)))
        logger.debug(f"Screen: {self.name} active_run_time: {active_run_time} / {self.duration}")
        return active_run_time

    def _is_connectable_streams_changed(self):
        """Returns True if previous_connectable_streams differs from connectable_streams."""
        return collections.Counter(self.connectable_streams) != collections.Counter(self.previous_connectable_streams)

    def update_screen(self):
        """Incrementally update streams when connectable streams change or on first draw.

        Healthy running streams whose target coordinates have not changed are kept alive
        without interruption (eliminating full-grid flicker when a single camera drops/recovers).
        """
        if self._is_connectable_streams_changed() or not self._drawn_once:
            logger.debug(
                f"Screen: {self.name}: needs update "
                f"(previous: {len(self.previous_connectable_streams)} / now: {len(self.connectable_streams)})"
            )
            self.placeholders_metadata = []

            nr_of_columns = max(1, int(self.nr_of_columns))
            fields = len(self.streams_to_draw)
            logger.debug(f"Screen: {self.name} number of fields = {fields}")

            # Stop any previously running stream that is no longer connectable
            connectable_set = set(self.streams_to_draw)
            stopped_any = False
            for stream_to_stop in self.streams_to_stop:
                if stream_to_stop not in connectable_set:
                    stream_to_stop.stop_stream()
                    stopped_any = True

            if fields == 0:
                if not self.hidden_state:
                    self.background_drawinstance.blank(refresh=False)
                self.placeholders_metadata.append({
                    "absposx": 0,
                    "absposy": 0,
                    "width": self.resolution_width,
                    "height": self.resolution_height,
                    "background_img_path": "images/noconnectable.png",
                })
                if not self.hidden_state:
                    self.draw_all_placeholders()
                self.previous_connectable_streams = list(self.connectable_streams)
                self._drawn_once = True
                return

            if fields <= nr_of_columns:
                nr_of_columns = fields

            nr_of_rows = math.ceil(float(fields) / nr_of_columns)
            normal_fieldwidth = max(1, self.resolution_width // nr_of_columns)
            normal_fieldheight = max(1, self.resolution_height // nr_of_rows)

            currentwindow = 1
            currentrowlength = nr_of_columns
            x1 = 0
            y1 = 0
            x2 = normal_fieldwidth
            y2 = normal_fieldheight

            # Phase 1: Compute target geometry for every connectable stream
            stream_targets = []
            for stream in self.streams_to_draw:
                if currentwindow == 1:
                    x1 = 0
                    x2 = normal_fieldwidth
                elif currentwindow > currentrowlength:
                    x1 = 0
                    x2 = normal_fieldwidth
                    y1 += normal_fieldheight
                    y2 += normal_fieldheight
                    currentrowlength += nr_of_columns
                else:
                    x1 += normal_fieldwidth
                    x2 += normal_fieldwidth

                if currentwindow == fields:
                    free_horizontal_pixels = self.resolution_width - x2
                    nr_of_placeholders = free_horizontal_pixels // normal_fieldwidth
                    if nr_of_placeholders > 0:
                        logger.debug(
                            f"Screen: {self.name}: filling {nr_of_placeholders} unused slot(s) with placeholders"
                        )
                        placeholder_x = x1 + normal_fieldwidth
                        placeholder_y = y1
                        for _ in range(nr_of_placeholders):
                            self.placeholders_metadata.append({
                                "absposx": placeholder_x,
                                "absposy": placeholder_y,
                                "width": normal_fieldwidth,
                                "height": normal_fieldheight,
                                "background_img_path": "images/placeholder.png",
                            })
                            placeholder_x += normal_fieldwidth

                target_coords = list(stream.force_coordinates) if stream.force_coordinates else [x1, y1, x2, y2]
                stream_targets.append((stream, target_coords))
                currentwindow += 1

            # Phase 2: Determine which streams actually need launching vs can stay alive uninterrupted
            to_launch = []
            for stream, target_coords in stream_targets:
                same_coords = (stream.coordinates == target_coords)
                same_state = (stream.hidden == self.hidden_state and stream.rotate90 == self.rotate90)
                if stream.is_running() and same_coords and same_state:
                    logger.debug(f"Screen: {self.name}: keeping healthy {stream.name} running uninterrupted")
                    continue
                if stream.streamprocess is not None:
                    stream.stop_stream()
                    stopped_any = True
                to_launch.append((stream, target_coords))

            # Clear stale background slots when initial draw or streams moved/stopped
            if not self.hidden_state and (not self._drawn_once or stopped_any):
                self.background_drawinstance.blank(refresh=False)

            for stream, target_coords in to_launch:
                logger.debug(f"Screen: {self.name} Launching {stream.name}")
                stream.launch_stream(target_coords, self.hidden_state, self.rotate90)

            # Wait only for newly launched windows in a single shared polling loop
            if to_launch:
                self._wait_for_streams_init([s for s, _ in to_launch])

            # Ensure showontop overlays remain stacked above any newly launched stream
            if to_launch and not self.hidden_state:
                for stream in self.streams_to_draw:
                    if stream.showontop and stream.is_running():
                        stream._run_wmctrl_state('add,above')

            if not self.hidden_state:
                self.draw_all_placeholders()

            self._drawn_once = True
        else:
            logger.debug(
                f"Screen: {self.name}: Connectable camera streams unchanged "
                f"({len(self.connectable_streams)}), skipping full redraw"
            )

        self.previous_connectable_streams = list(self.connectable_streams)

    def get_status(self):
        """Returns the status of the screen for API reporting."""
        return {
            "name": self.name,
            "duration": self.duration,
            "run_time": self.get_active_run_time(),
            "streams": [s.get_status() for s in self.all_streams],
            "hidden": self.hidden_state,
        }


