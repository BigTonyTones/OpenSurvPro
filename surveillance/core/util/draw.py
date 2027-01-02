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
        self._standby_button_rects = []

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

    def blank(self, refresh=True, message=None, screen_buttons=None):
        """Draws the matte obsidian background with optional status message and touch override buttons."""
        if self.disable_pygame:
            return

        self._standby_button_rects = []

        if self._gradient_surface is not None:
            self.surface.blit(self._gradient_surface, (0, 0))
        else:
            self.surface.fill((9, 9, 11))

        buttons = list(screen_buttons) if screen_buttons else []
        pygame.mouse.set_visible(bool(buttons))

        msg_rect = None
        if message:
            try:
                if not pygame.font.get_init():
                    pygame.font.init()
                font_size = max(18, min(32, int(self.resolution_height * 0.024)))
                font = pygame.font.SysFont("dejavusans,arial,sans-serif", font_size)
                text_surf = font.render(str(message), True, (180, 184, 194))
                pad_x = 24
                pad_y = 12
                box_w = text_surf.get_width() + pad_x * 2
                box_h = text_surf.get_height() + pad_y * 2
                box_x = (self.resolution_width - box_w) // 2
                if buttons:
                    box_y = max(32, (self.resolution_height // 2) - box_h - 36)
                else:
                    box_y = (self.resolution_height - box_h) // 2
                msg_rect = pygame.Rect(box_x, box_y, box_w, box_h)
                pygame.draw.rect(self.surface, (22, 22, 27), msg_rect, border_radius=10)
                pygame.draw.rect(self.surface, (46, 48, 56), msg_rect, width=1, border_radius=10)
                self.surface.blit(text_surf, (box_x + pad_x, box_y + pad_y))
            except Exception as e:
                logger.debug(f"Draw: {self.name} Error drawing blank message: {e}")

        if buttons:
            try:
                if not pygame.font.get_init():
                    pygame.font.init()
                btn_font_size = max(16, min(26, int(self.resolution_height * 0.021)))
                btn_font = pygame.font.SysFont("dejavusans,arial,sans-serif", btn_font_size)
                btn_h = max(48, min(64, int(self.resolution_height * 0.06)))
                btn_pad_x = 24
                gap = 16
                max_row_w = int(self.resolution_width * 0.85)

                rendered = []
                for idx, label in buttons:
                    surf = btn_font.render(str(label), True, (243, 244, 246))
                    w = max(160, surf.get_width() + btn_pad_x * 2)
                    rendered.append((idx, surf, w))

                rows = []
                cur_row = []
                cur_w = 0
                for item in rendered:
                    w = item[2]
                    next_w = cur_w + (gap if cur_row else 0) + w
                    if cur_row and next_w > max_row_w:
                        rows.append((cur_row, cur_w))
                        cur_row = [item]
                        cur_w = w
                    else:
                        cur_row.append(item)
                        cur_w = next_w
                if cur_row:
                    rows.append((cur_row, cur_w))

                total_h = len(rows) * btn_h + max(0, len(rows) - 1) * gap
                if msg_rect is not None:
                    start_y = msg_rect.bottom + 28
                else:
                    start_y = (self.resolution_height - total_h) // 2

                y = start_y
                for row_items, row_w in rows:
                    x = (self.resolution_width - row_w) // 2
                    for idx, surf, w in row_items:
                        rect = pygame.Rect(x, y, w, btn_h)
                        pygame.draw.rect(self.surface, (28, 30, 38), rect, border_radius=8)
                        pygame.draw.rect(self.surface, (70, 76, 92), rect, width=1, border_radius=8)
                        tx = x + (w - surf.get_width()) // 2
                        ty = y + (btn_h - surf.get_height()) // 2
                        self.surface.blit(surf, (tx, ty))
                        self._standby_button_rects.append((rect, idx))
                        x += w + gap
                    y += btn_h + gap
            except Exception as e:
                logger.debug(f"Draw: {self.name} Error drawing standby buttons: {e}")

        if refresh:
            pygame.display.flip()

    def check_input(self):
        if self.disable_pygame:
            return None

        try:
            for event in pygame.event.get():
                if event.type == pygame.QUIT:
                    return "end_event"
                if event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
                    pos = event.pos
                    for rect, screen_idx in self._standby_button_rects:
                        if rect.collidepoint(pos):
                            logger.info(f"Draw: {self.name} Standby touch button clicked for screen {screen_idx + 1}")
                            return ("standby_enable_screen", screen_idx)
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


