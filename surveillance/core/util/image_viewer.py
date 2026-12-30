#!/usr/bin/python3
# Run over ssh with DISPLAY=:0 in front of command
# Example: cd /home/opensurv/lib/; DISPLAY=:0 python3 core/util/image_viewer.py 100 100 500 400 10 20 https://images.opensurv.net/demo.png "test" 1

import base64
import io
import os
import signal
import sys
import time
import urllib.parse
import urllib.request
from urllib.parse import urlparse

import pygame
from setuplogging import setup_logging

REQUEST_TIMEOUT = 10
REFRESH_INTERVAL = 2.0
MAX_CONSECUTIVE_FAILURES = 3

running = True


def _handle_signal(_signum, _frame):
    global running
    running = False


signal.signal(signal.SIGTERM, _handle_signal)
signal.signal(signal.SIGINT, _handle_signal)


def _open_http_image(url):
    """Fetch HTTP/HTTPS image with timeout, User-Agent, and Basic Auth support."""
    parsed = urlparse(url)
    headers = {"User-Agent": "Mozilla/5.0"}
    if parsed.username is not None and parsed.password is not None:
        host_info = parsed.netloc.rpartition("@")[-1]
        clean_url = parsed._replace(netloc=host_info).geturl()
        req = urllib.request.Request(clean_url, None, headers)
        cred = f"{parsed.username}:{parsed.password}"
        token = base64.b64encode(cred.encode("utf-8")).decode("ascii")
        req.add_header("Authorization", f"Basic {token}")
    else:
        req = urllib.request.Request(url, None, headers)
    with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
        return resp.read()


def main():
    global running

    if len(sys.argv) != 10:
        print("Usage: image_viewer.py x1 y1 x2 y2 x_offset y_offset image_url_or_path window_title rotate90")
        sys.exit(1)

    x1, y1, x2, y2 = map(int, sys.argv[1:5])
    x_offset, y_offset = map(int, sys.argv[5:7])
    image_source = sys.argv[7]
    window_title = sys.argv[8]
    rotate90 = int(sys.argv[9])

    logger = setup_logging(f"image_viewer_{window_title}.log", __name__)
    logger.debug(
        f"image_viewer_{window_title} starting with coords=({x1},{y1},{x2},{y2}), "
        f"offset=({x_offset},{y_offset}), rotate90={rotate90}"
    )

    pygame.display.init()

    screen_info = pygame.display.Info()
    screen_width = max(1, screen_info.current_w)
    screen_height = max(1, screen_info.current_h)

    x1 = max(0, min(x1, screen_width - 1))
    y1 = max(0, min(y1, screen_height - 1))
    x2 = max(x1 + 1, min(x2, screen_width))
    y2 = max(y1 + 1, min(y2, screen_height))

    window_width = max(1, x2 - x1)
    window_height = max(1, y2 - y1)

    # Set window position right before creating SDL window using clamped coordinates
    os.environ["SDL_VIDEO_WINDOW_POS"] = f"{x1 + x_offset},{y1 + y_offset}"

    screen = pygame.display.set_mode((window_width, window_height), pygame.NOFRAME)
    pygame.mouse.set_visible(False)
    pygame.display.set_caption(window_title)

    is_local_file = image_source.startswith("file://")
    local_path = urllib.parse.unquote(urlparse(image_source).path) if is_local_file else None
    last_file_mtime = None

    def load_image(force=False):
        nonlocal last_file_mtime
        try:
            if image_source.startswith(("http://", "https://")):
                image_bytes = _open_http_image(image_source)
                img = pygame.image.load(io.BytesIO(image_bytes)).convert()
            elif is_local_file:
                current_mtime = os.path.getmtime(local_path)
                if not force and last_file_mtime == current_mtime:
                    return "UNCHANGED"
                img = pygame.image.load(local_path).convert()
                last_file_mtime = current_mtime
            else:
                logger.error(
                    f"image_viewer_{window_title}: Image source must start with http://, https://, or file://"
                )
                sys.exit(1)

            if rotate90 == 1:
                img = pygame.transform.rotate(img, -90)

            try:
                return pygame.transform.smoothscale(img, (window_width, window_height))
            except (ValueError, pygame.error):
                return pygame.transform.scale(img, (window_width, window_height))
        except Exception as e:
            logger.debug(f"image_viewer_{window_title} Error loading image: {e}")
            return None

    image = load_image(force=True)
    if image is None or image == "UNCHANGED":
        logger.error(f"image_viewer_{window_title} Failed to load initial image. Exiting.")
        pygame.display.quit()
        sys.exit(1)

    screen.blit(image, (0, 0))
    pygame.display.flip()

    last_refresh_time = time.monotonic()
    consecutive_failures = 0

    while running:
        needs_redraw = False
        for event in pygame.event.get():
            if event.type == pygame.QUIT:
                running = False
            elif event.type == pygame.VIDEOEXPOSE:
                needs_redraw = True

        if not running:
            break

        now = time.monotonic()
        if now - last_refresh_time >= REFRESH_INTERVAL:
            last_refresh_time = now
            new_image = load_image(force=False)
            if new_image is None:
                consecutive_failures += 1
                logger.warning(
                    f"image_viewer_{window_title}: Refresh failed ({consecutive_failures}/{MAX_CONSECUTIVE_FAILURES})"
                )
                if consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
                    logger.error(f"image_viewer_{window_title}: Too many refresh failures. Exiting.")
                    pygame.display.quit()
                    sys.exit(1)
            elif new_image != "UNCHANGED":
                consecutive_failures = 0
                image = new_image
                needs_redraw = True
            else:
                consecutive_failures = 0

        if needs_redraw:
            screen.blit(image, (0, 0))
            pygame.display.flip()

        time.sleep(0.5)

    pygame.display.quit()


if __name__ == "__main__":
    main()

