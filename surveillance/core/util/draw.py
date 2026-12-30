import logging
import os
import pygame

from .config import resolve_asset_path

logger = logging.getLogger('l_default')

_F_KEYS = (
    pygame.K_F1, pygame.K_F2, pygame.K_F3, pygame.K_F4,
    pygame.K_F5, pygame.K_F6, pygame.K_F7, pygame.K_F8,
    pygame.K_F9, pygame.K_F10, pygame.K_F11, pygame.K_F12,
)
_KP_KEYS = (
    pygame.K_KP0, pygame.K_KP1, pygame.K_KP2, pygame.K_KP3, pygame.K_KP4,
    pygame.K_KP5, pygame.K_KP6, pygame.K_KP7, pygame.K_KP8, pygame.K_KP9,
)


class Draw:
    """This class manages all non-video draw elements on the background Pygame surface."""

    def __init__(self, resolution, disable_pygame, name, xdisplay_id, x_offset, y_offset):
        self.resolution_width = max(1, int(resolution[0]))
        self.resolution_height = max(1, int(resolution[1]))
        self.name = name
        self.disable_pygame = disable_pygame
        self.xdisplay_id = xdisplay_id
        self._image_cache = {}
        self._gradient_surface = None

        os.environ["DISPLAY"] = self.xdisplay_id
        os.environ['SDL_VIDEO_WINDOW_POS'] = f'{x_offset},{y_offset}'

        if self.disable_pygame:
            logger.debug(
                f"Draw: {self.name} draw.init pygame is disabled, no status backgrounds will be drawn"
            )
        else:
            # Initialize only the display subsystem to avoid locking audio/joystick devices
            pygame.display.init()
            self.surface = pygame.display.set_mode(
                (self.resolution_width, self.resolution_height), pygame.NOFRAME
            )
            pygame.mouse.set_visible(False)
            self._gradient_surface = self._build_gradient_surface()

        logger.debug(f"Draw: {self.name} draw.init finished on DISPLAY {self.xdisplay_id}")

    def _build_gradient_surface(self):
        """Pre-render a clean matte obsidian canvas matching the Station Console palette."""
        surf = pygame.Surface((self.resolution_width, self.resolution_height))
        surf.fill((9, 9, 11))
        return surf.convert()

    def _get_scaled_image(self, background_img_path, width, height, rotate90):
        resolved_path = resolve_asset_path(background_img_path)
        try:
            mtime = os.path.getmtime(resolved_path)
        except OSError:
            mtime = 0

        cache_key = (resolved_path, mtime, width, height, bool(rotate90))
        cached = self._image_cache.get(cache_key)
        if cached is not None:
            return cached

        img = pygame.image.load(resolved_path).convert_alpha()
        if rotate90:
            img = pygame.transform.rotate(img, -90)
        try:
            img = pygame.transform.smoothscale(img, (width, height))
        except (ValueError, pygame.error):
            img = pygame.transform.scale(img, (width, height))

        # Keep cache bounded
        if len(self._image_cache) >= 32:
            self._image_cache.clear()
        self._image_cache[cache_key] = img
        return img

    def placeholder(self, absposx, absposy, width, height, background_img_path, rotate90, refresh=True):
        """Draws a cached placeholder image with optional subtle border."""
        if self.disable_pygame:
            logger.debug(f"Draw: {self.name} Refuse to create placeholder since pygame is disabled")
            return None

        width = max(1, int(width))
        height = max(1, int(height))
        absposx = int(absposx)
        absposy = int(absposy)

        try:
            background_img = self._get_scaled_image(background_img_path, width, height, rotate90)
            self.surface.blit(background_img, (absposx, absposy))
            # Draw subtle hairline divider on tiled placeholders (skip full-screen splashes)
            if width < self.resolution_width or height < self.resolution_height:
                pygame.draw.rect(self.surface, (34, 34, 38), (absposx, absposy, width, height), 1)
            if refresh:
                self.refresh()
            return background_img
        except Exception as e:
            logger.error(f"Draw: {self.name} Error drawing placeholder ({background_img_path}): {e}")
            return None

    def blank(self, refresh=True):
        """Draws the pre-rendered deep-space vertical gradient background."""
        if self.disable_pygame:
            return

        if self._gradient_surface is not None:
            self.surface.blit(self._gradient_surface, (0, 0))
        else:
            self.surface.fill((15, 12, 41))
        if refresh:
            pygame.display.flip()

    def check_input(self):
        if self.disable_pygame:
            return None

        try:
            for event in pygame.event.get():
                if event.type == pygame.QUIT:
                    return "end_event"
                if event.type == pygame.KEYDOWN:
                    if event.key in (pygame.K_q, pygame.K_a, pygame.K_KP_DIVIDE, pygame.K_BACKSPACE):
                        logger.debug(f"Draw: {self.name} End keypress detected.")
                        return "end_event"
                    if event.key in (pygame.K_n, pygame.K_SPACE, pygame.K_KP_PLUS):
                        logger.debug(f"Draw: {self.name} Next-screen keypress detected.")
                        return "next_event"
                    if event.key in (pygame.K_r, pygame.K_KP_PERIOD, pygame.K_COMMA):
                        logger.debug(f"Draw: {self.name} Resume-rotation keypress detected.")
                        return "resume_rotation"
                    if event.key in (pygame.K_p, pygame.K_KP_MULTIPLY):
                        logger.debug(f"Draw: {self.name} Pause-rotation keypress detected.")
                        return "pause_rotation"
                    if event.key in _F_KEYS:
                        idx = _F_KEYS.index(event.key)
                        logger.debug(f"Draw: {self.name} Keypress 'F{idx + 1}' detected")
                        return idx
                    if event.key in _KP_KEYS:
                        idx = _KP_KEYS.index(event.key)
                        logger.debug(f"Draw: {self.name} Keypress 'keypad {idx}' detected")
                        return idx
                    logger.debug(f"Draw: {self.name} Unmapped key {event.key} ignored")
        except pygame.error as e:
            logger.error(f"Draw: {self.name} pygame error in check_input: {e!r}")
            return "end_event"
        return None

    def refresh(self):
        if not self.disable_pygame:
            pygame.display.flip()

    def destroy(self):
        if not self.disable_pygame:
            logger.debug(f"Draw: {self.name} destroy")
            self._image_cache.clear()
            self._gradient_surface = None
            pygame.display.quit()


