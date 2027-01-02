import logging
import os
import subprocess
import yaml

from .Screen import Screen
from .util.config import resolve_config_path
from .util.draw import Draw

logger = logging.getLogger('l_default')


class ScreenManager:
    """This class creates and handles screen objects and rotation."""

    def __init__(self, screen_manager_name, monitor, enable_caching_next_screen, disable_pygame):
        self.name = screen_manager_name
        self.firstrun = True
        self.monitor = monitor
        self.activeindex = 0
        self.disable_pygame = disable_pygame
        self._pygame_window_id = None
        self.screens_cfg = []
        self.disable_autorotation = False
        self.is_deactivated = False
        self.standby_message_enabled = False
        self.standby_touch_override = False
        self.allowed_screens = None
        self.all_screens = []
        self.max_index = -1

        self._init_background_drawinstance()
        self._fetch_display_config()

        self.enable_caching_next_screen = enable_caching_next_screen
        self.futurecacheindex = 1 if len(self.screens_cfg) > 1 else 0
        self.currentcacheindex = -1

        self._init_screens()

    def _fetch_display_config(self):
        monitor_idx = int(self.monitor['monitor_number']) + 1
        configpath = resolve_config_path(f"monitor{monitor_idx}.yml")
        logger.debug(f"ScreenManager: {self.name}: Looking for config file {configpath}")
        if not os.path.isfile(configpath):
            logger.warning(f"ScreenManager: {self.name}: Config file {configpath} not found; monitor has no configured screens")
            self.screens_cfg = []
            self.disable_autorotation = True
            return

        with open(configpath, 'r', encoding='utf-8') as ymlfile:
            cfg = yaml.safe_load(ymlfile) or {}
            essentials = cfg.get('essentials') or {}
            self.screens_cfg = essentials.get('screens') or []
            self.disable_autorotation = bool(essentials.get('disable_autorotation', False))

    def _get_allowed_indices(self):
        if not self.all_screens:
            return []
        if self.allowed_screens:
            valid = [i for i in self.allowed_screens if 0 <= i <= self.max_index]
            if valid:
                return valid
        return list(range(len(self.all_screens)))

    def _get_next_allowed_index(self, from_index):
        allowed = self._get_allowed_indices()
        if not allowed:
            return 0
        if from_index in allowed:
            pos = allowed.index(from_index)
            return allowed[(pos + 1) % len(allowed)]
        return allowed[0]

    def set_allowed_screens(self, allowed_indices):
        """Restrict active/rotating screens to a subset of 0-based indices (None = all screens)."""
        if allowed_indices:
            normalized = []
            for i in allowed_indices:
                if isinstance(i, int) and 0 <= i <= self.max_index and i not in normalized:
                    normalized.append(i)
            if not normalized:
                normalized = None
        else:
            normalized = None

        if normalized == self.allowed_screens:
            return

        self.allowed_screens = normalized
        logger.info(f"ScreenManager: {self.name}: allowed_screens set to {self.allowed_screens}")

        if self.is_deactivated or not self.all_screens:
            return

        allowed = self._get_allowed_indices()
        if self.activeindex not in allowed:
            self.force_show_screen(allowed[0])
            return

        if len(allowed) <= 1:
            if 0 <= self.currentcacheindex <= self.max_index:
                self.all_screens[self.currentcacheindex].hide_all_streams()
                self.all_screens[self.currentcacheindex].destroy()
                self.currentcacheindex = -1
        elif self.currentcacheindex not in allowed:
            if 0 <= self.currentcacheindex <= self.max_index:
                self.all_screens[self.currentcacheindex].hide_all_streams()
                self.all_screens[self.currentcacheindex].destroy()
                self.currentcacheindex = -1
            self.futurecacheindex = self._get_next_allowed_index(self.activeindex)
            self._create_cached_screen()

    def deactivate(self, show_message=False, allow_touch_override=False, message="Schedule screen currently disabled"):
        """Stop all streams and blank the display (standby mode)."""
        show_msg = bool(show_message)
        allow_touch = bool(allow_touch_override)
        screen_buttons = [(i, f"Enable Screen {i + 1}") for i in range(len(self.all_screens))] if (allow_touch and self.all_screens) else None
        if self.is_deactivated:
            if self.standby_message_enabled != show_msg or self.standby_touch_override != allow_touch:
                self.standby_message_enabled = show_msg
                self.standby_touch_override = allow_touch
                self.background_drawinstance.blank(
                    refresh=True,
                    message=message if show_msg else None,
                    screen_buttons=screen_buttons,
                )
            return
        logger.info(
            f"ScreenManager: {self.name}: Deactivating display output "
            f"(standby, show_message={show_msg}, allow_touch={allow_touch})"
        )
        self.is_deactivated = True
        self.standby_message_enabled = show_msg
        self.standby_touch_override = allow_touch
        for screen in self.all_screens:
            screen.hide_all_streams()
            screen.destroy()
        self.currentcacheindex = -1
        self.background_drawinstance.blank(
            refresh=True,
            message=message if show_msg else None,
            screen_buttons=screen_buttons,
        )

    def reactivate(self, initial_screen_index=None):
        """Resume display output from standby mode."""
        if not self.is_deactivated:
            return
        logger.info(f"ScreenManager: {self.name}: Reactivating display output")
        self.is_deactivated = False
        self.standby_touch_override = False
        if not self.background_drawinstance.disable_pygame:
            try:
                import pygame
                pygame.mouse.set_visible(False)
            except Exception:
                pass
        allowed = self._get_allowed_indices()
        if initial_screen_index is not None and 0 <= initial_screen_index <= self.max_index:
            self.activeindex = initial_screen_index
        elif allowed and self.activeindex not in allowed:
            self.activeindex = allowed[0]
        if self.all_screens:
            self.background_drawinstance.placeholder(
                0,
                0,
                int(self.monitor["resolution"]["width"]),
                int(self.monitor["resolution"]["height"]),
                "images/connecting.png",
                self.all_screens[self.activeindex].get_rotate90(),
            )
            self.bootstrap()

    def _create_cached_screen(self):
        allowed = self._get_allowed_indices()
        if len(allowed) <= 1:
            return

        if self.futurecacheindex not in allowed:
            self.futurecacheindex = self._get_next_allowed_index(self.activeindex)

        future_screen = self.all_screens[self.futurecacheindex]
        if self.get_future_cached_screen_disable_probing_for_all_streams():
            future_screen.update_connectable_streams(skip=True)
        else:
            future_screen.update_connectable_streams(skip=False)

        if self.enable_caching_next_screen:
            logger.debug(
                f"ScreenManager: {self.name}: _create_cached_screen with index {self.futurecacheindex} "
                f"updating screen: {future_screen.name} in cache"
            )
            future_screen.update_screen()
        else:
            logger.debug(
                f"ScreenManager: {self.name}: Skip caching screen {future_screen.name} "
                f"(enable_caching_next_screen={self.enable_caching_next_screen})"
            )

        self.currentcacheindex = self.futurecacheindex
        self.futurecacheindex = self._get_next_allowed_index(self.futurecacheindex)

    def get_active_screen_run_time(self):
        if not self.all_screens:
            return 0
        return self.all_screens[self.activeindex].get_active_run_time()

    def get_active_screen_duration(self):
        if not self.all_screens:
            return 30
        return self.all_screens[self.activeindex].duration

    def get_active_screen_disable_probing_for_all_streams(self):
        if not self.all_screens:
            return True
        return self.all_screens[self.activeindex].disable_probing_for_all_streams

    def get_future_cached_screen_disable_probing_for_all_streams(self):
        if not self.all_screens:
            return True
        return self.all_screens[self.futurecacheindex].disable_probing_for_all_streams

    def force_show_screen(self, requested_index):
        """Force a particular screen (0-indexed) to be shown on-screen."""
        if self.is_deactivated or not self.all_screens:
            return

        logger.debug(f"ScreenManager: {self.name}: activeindex={self.activeindex}, futurecacheindex={self.futurecacheindex}")
        if requested_index < 0 or requested_index > self.max_index:
            logger.debug(f"ScreenManager: {self.name}: Force screen {requested_index + 1} requested, does not exist")
        elif requested_index == self.activeindex:
            logger.debug(f"ScreenManager: {self.name}: Force screen {requested_index + 1} already active")
        elif requested_index == self.currentcacheindex:
            logger.debug(f"ScreenManager: {self.name}: Force screen {requested_index + 1} already in cache, rotating")
            self.rotate_next()
        else:
            logger.debug(f"ScreenManager: {self.name}: Force screen {requested_index + 1} requested")

            # Show loading screen
            self.background_drawinstance.placeholder(
                0,
                0,
                int(self.monitor["resolution"]["width"]),
                int(self.monitor["resolution"]["height"]),
                "images/loading.png",
                self.all_screens[requested_index].get_rotate90(),
            )
            # Destroy current active and cached screens
            self.all_screens[self.activeindex].hide_all_streams()
            self.all_screens[self.activeindex].destroy()
            if 0 <= self.currentcacheindex <= self.max_index:
                self.all_screens[self.currentcacheindex].hide_all_streams()
                self.all_screens[self.currentcacheindex].destroy()
                self.currentcacheindex = -1

            # Show new requested screen
            self.activeindex = requested_index
            self.all_screens[requested_index].reset_active_timer()
            # Optimistically skip probing for faster forced switch
            self.all_screens[requested_index].update_connectable_streams(skip=True)
            self.all_screens[requested_index].update_screen()
            self.all_screens[requested_index].unhide_all_streams()
            self.focus_background_pygame()

            # Cache next screen for upcoming normal rotation
            allowed = self._get_allowed_indices()
            if len(allowed) > 1:
                self.futurecacheindex = self._get_next_allowed_index(requested_index)
                self._create_cached_screen()
                self.focus_background_pygame()

    def bootstrap(self):
        """Bootstraps the screen carousel: brings active screen live first, then pre-caches next screen."""
        if self.is_deactivated or not self.all_screens:
            logger.warning(f"ScreenManager: {self.name}: bootstrap skipped (deactivated={self.is_deactivated})")
            return

        allowed = self._get_allowed_indices()
        if allowed and self.activeindex not in allowed:
            self.activeindex = allowed[0]

        logger.debug(f"ScreenManager: {self.name}: bootstrap: starting active screen {self.all_screens[self.activeindex].name}")
        # Bring screen 1 live immediately so users see cameras as fast as possible
        self.update_active_screen()
        self.all_screens[self.activeindex].unhide_all_streams()
        self.all_screens[self.activeindex].reset_active_timer()
        self.focus_background_pygame()

        # Pre-cache next screen in the background if more than one screen is configured
        if len(allowed) > 1:
            self.futurecacheindex = self._get_next_allowed_index(self.activeindex)
            self._create_cached_screen()
            self.focus_background_pygame()

    def rotate_next(self):
        """Destroys current screen and reveals the cached next screen, then pre-caches the following screen."""
        if self.is_deactivated or not self.all_screens:
            return

        allowed = self._get_allowed_indices()
        if len(allowed) <= 1:
            logger.debug(f"ScreenManager: {self.name}: rotate_next: only one allowed screen, do not rotate")
            self.all_screens[self.activeindex].reset_active_timer()
            return

        if self.currentcacheindex not in allowed:
            self.futurecacheindex = self._get_next_allowed_index(self.activeindex)
            self._create_cached_screen()

        logger.debug(
            f"ScreenManager: {self.name}: rotate_next: BEFORE rotate "
            f"futurecacheindex={self.futurecacheindex}, activeindex={self.activeindex}, max_index={self.max_index}"
        )

        next_screen = self.all_screens[self.currentcacheindex]

        # Show loading background while transitioning
        self.background_drawinstance.placeholder(
            0,
            0,
            int(self.monitor["resolution"]["width"]),
            int(self.monitor["resolution"]["height"]),
            "images/loading.png",
            next_screen.get_rotate90(),
        )

        self.all_screens[self.activeindex].hide_all_streams()
        self.all_screens[self.activeindex].destroy()

        logger.debug(f"ScreenManager: {self.name}: rotate_next: activating {next_screen.name}")
        next_screen.reset_active_timer()
        next_screen.update_screen()
        next_screen.unhide_all_streams()

        self.activeindex = self.currentcacheindex
        self.focus_background_pygame()

        # Prepare cache for the next rotation
        self._create_cached_screen()
        self.focus_background_pygame()
        logger.debug(
            f"ScreenManager: {self.name}: rotate_next: AFTER rotate "
            f"futurecacheindex={self.futurecacheindex}, activeindex={self.activeindex}, max_index={self.max_index}"
        )

    def _find_pygame_window_id(self):
        """Locate and cache the pygame background window ID via wmctrl."""
        try:
            wmctrl_output = subprocess.check_output(
                ['wmctrl', '-l'],
                text=True,
                timeout=2,
            )
            for line in wmctrl_output.splitlines():
                if "pygame window" in line:
                    self._pygame_window_id = line.split()[0]
                    return self._pygame_window_id
        except (subprocess.SubprocessError, FileNotFoundError, OSError) as e:
            logger.debug(f"ScreenManager: {self.name}: _find_pygame_window_id failed: {e}")
        return None

    def focus_background_pygame(self):
        """Focus the pygame window so X11 delivers keyboard shortcuts to it."""
        if self.disable_pygame:
            return

        window_id = self._pygame_window_id or self._find_pygame_window_id()
        if not window_id:
            logger.debug(f"ScreenManager: {self.name}: focus_background_pygame: pygame window not found")
            return

        try:
            # Skip refocus if pygame window is already focused
            current = subprocess.run(
                ['xdotool', 'getwindowfocus'],
                capture_output=True,
                text=True,
                timeout=2,
            )
            if current.returncode == 0 and current.stdout.strip():
                try:
                    if int(current.stdout.strip()) == int(window_id, 16):
                        return
                except ValueError:
                    pass

            res = subprocess.run(
                ['xdotool', 'windowfocus', window_id],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=2,
            )
            if res.returncode != 0:
                # Cached window ID may be stale; re-discover once
                self._pygame_window_id = None
                window_id = self._find_pygame_window_id()
                if window_id:
                    subprocess.run(
                        ['xdotool', 'windowfocus', window_id],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=2,
                    )
        except (subprocess.SubprocessError, FileNotFoundError, OSError) as e:
            logger.debug(f"ScreenManager: {self.name}: focus_background_pygame error: {e}")

    def _init_screens(self):
        """Instantiate all Screen objects from config."""
        self.all_screens = []
        self.max_index = len(self.screens_cfg) - 1
        for counter, screen_cfg in enumerate(self.screens_cfg, start=1):
            logger.debug(f"ScreenManager: {self.name}: _init_screens: Initialising screen {counter}")
            self.all_screens.append(
                Screen(f"{self.name}_screen{counter}", screen_cfg, self.monitor, self.background_drawinstance)
            )

        if self.all_screens:
            # Show startup splash/connecting screen on boot
            self.background_drawinstance.placeholder(
                0,
                0,
                int(self.monitor["resolution"]["width"]),
                int(self.monitor["resolution"]["height"]),
                "images/connecting.png",
                self.all_screens[self.activeindex].get_rotate90(),
            )

    def get_disable_autorotation(self):
        return self.disable_autorotation

    def _init_background_drawinstance(self):
        self.background_drawinstance = Draw(
            [int(self.monitor["resolution"]["width"]), int(self.monitor["resolution"]["height"])],
            self.disable_pygame,
            self.name,
            self.monitor['xdisplay_id'],
            self.monitor['x_offset'],
            self.monitor['y_offset'],
        )

    def get_background_drawinstance(self):
        return self.background_drawinstance

    def update_active_screen(self, skip_update_connectable_camera=False):
        """Probe and update connectable camera streams on the currently displayed screen."""
        if self.is_deactivated or not self.all_screens:
            return
        active_screen = self.all_screens[self.activeindex]
        logger.debug(f"ScreenManager: {self.name}: update_active_screen {active_screen.name}")
        skip = bool(skip_update_connectable_camera or self.get_active_screen_disable_probing_for_all_streams())
        active_screen.update_connectable_streams(skip=skip)
        changed = active_screen._is_connectable_streams_changed() or not active_screen._drawn_once
        active_screen.update_screen()
        if changed:
            self.focus_background_pygame()

    def run_watchdogs_active_screen(self):
        if self.is_deactivated or not self.all_screens:
            return
        active_screen = self.all_screens[self.activeindex]
        logger.debug(f"ScreenManager: {self.name}: run_watchdogs_active_screen for {active_screen.name}")
        if active_screen.run_screen_watchdogs():
            self.focus_background_pygame()

    def destroy(self):
        logger.debug(f"ScreenManager: {self.name}: Destroying all screens")
        for screen in self.all_screens:
            screen.destroy()
        self.background_drawinstance.destroy()

    def get_status(self):
        """Returns the status of the screen manager for API reporting."""
        active_screen_status = {}
        if self.all_screens and 0 <= self.activeindex < len(self.all_screens):
            active_screen_status = self.all_screens[self.activeindex].get_status()

        return {
            "name": self.name,
            "monitor": self.monitor,
            "active_index": self.activeindex,
            "active_screen": active_screen_status,
            "disable_autorotation": self.disable_autorotation,
            "is_deactivated": self.is_deactivated,
            "allowed_screens": self.allowed_screens,
            "effective_screens_count": len(self._get_allowed_indices()),
            "screens_count": len(self.all_screens),
            "screens": [{"index": idx, "name": s.name, "duration": s.duration} for idx, s in enumerate(self.all_screens)],
        }

