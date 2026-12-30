import datetime
import logging
import os
import shutil
import socket
import subprocess

import psutil
from PIL import Image, ImageDraw, ImageFont

logger = logging.getLogger("l_default")

# Prefer clean Helvetica-style / humanist sans-serif fonts (avoid clunky monospace on display cards)
_BOLD_FONT_CANDIDATES = (
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "segoeuib.ttf",
    "arialbd.ttf",
    "DejaVuSans-Bold.ttf",
)

_REGULAR_FONT_CANDIDATES = (
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSans.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "segoeui.ttf",
    "arial.ttf",
    "DejaVuSans.ttf",
)


def _load_font(candidates, size):
    size = max(10, int(round(size)))
    for font_path in candidates:
        try:
            return ImageFont.truetype(font_path, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _truncate_text(draw, text, font, max_width):
    """Truncate text with '...' if its rendered pixel width exceeds max_width."""
    text = str(text)
    if max_width <= 0 or draw.textlength(text, font=font) <= max_width:
        return text
    ellipsis = "..."
    ellipsis_w = draw.textlength(ellipsis, font=font)
    if ellipsis_w >= max_width:
        return ellipsis
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if draw.textlength(text[:mid], font=font) + ellipsis_w <= max_width:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo].rstrip() + ellipsis


def _draw_text_centered_y(draw, x, cy, text, font, fill):
    """Draw text vertically centered around cy using exact font bounding box."""
    bbox = draw.textbbox((0, 0), text, font=font)
    text_h = bbox[3] - bbox[1]
    y = int(round(cy - (text_h / 2) - bbox[1]))
    draw.text((int(round(x)), y), text, fill=fill, font=font)


def _draw_aa_dot(img, cx, cy, diameter, fill):
    """Draw a smooth 4x-supersampled circular status dot onto img."""
    d = max(4, int(round(diameter)))
    scale = 4
    ss = d * scale
    mask = Image.new("L", (ss, ss), 0)
    mdraw = ImageDraw.Draw(mask)
    mdraw.ellipse([0, 0, ss - 1, ss - 1], fill=255)
    resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS")
    mask = mask.resize((d, d), resample=resample)
    patch = Image.new("RGB", (d, d), fill)
    img.paste(patch, (int(round(cx - d / 2)), int(round(cy - d / 2))), mask)


def get_network_details():
    """Gathers current IP, Ethernet, and WiFi network telemetry."""
    details = {
        "hostname": socket.gethostname(),
        "model": "Linux Surveillance Host",
        "eth_ip": None,
        "wifi_ip": None,
        "wifi_ssid": None,
        "primary_ip": "127.0.0.1",
    }

    # Hardware model info
    for path in ("/proc/device-tree/model", "/sys/firmware/devicetree/base/model"):
        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8", errors="replace") as f:
                    model_str = f.read().strip("\0").strip()
                    if model_str:
                        details["model"] = model_str
                        break
            except OSError:
                pass

    # Primary routing IP
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 1))
            details["primary_ip"] = s.getsockname()[0]
    except OSError:
        pass

    # Inspect all network interfaces
    try:
        addrs = psutil.net_if_addrs()
        for iface, addr_list in addrs.items():
            for a in addr_list:
                if a.family == socket.AF_INET and not a.address.startswith("127."):
                    if iface.startswith(("eth", "en")) and not details["eth_ip"]:
                        details["eth_ip"] = a.address
                    elif iface.startswith("wl") and not details["wifi_ip"]:
                        details["wifi_ip"] = a.address
    except Exception as e:
        logger.debug(f"Splash: Error reading interface addrs: {e}")

    # Only probe Wi-Fi SSID when a wireless IP is active
    if details["wifi_ip"]:
        try:
            res = subprocess.run(
                ["iwgetid", "-r"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=2,
            )
            if res.returncode == 0 and res.stdout.strip():
                details["wifi_ssid"] = res.stdout.strip()
        except (subprocess.SubprocessError, FileNotFoundError, OSError):
            pass

        if not details["wifi_ssid"]:
            try:
                res = subprocess.run(
                    ["nmcli", "-t", "-f", "active,ssid", "dev", "wifi"],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    timeout=2,
                )
                if res.returncode == 0:
                    for line in res.stdout.splitlines():
                        if line.startswith("yes:"):
                            details["wifi_ssid"] = line.split("yes:", 1)[1].strip()
                            break
            except (subprocess.SubprocessError, FileNotFoundError, OSError):
                pass

    return details


def generate_splash_image(
    output_path,
    version="v3.0.0",
    width=1920,
    height=1080,
    status_badge="INITIALIZING",
    status_message="Connecting camera streams and preparing display layout...",
    status_accent=(234, 179, 8),
    network_details=None,
):
    """Generates a clean neutral-carbon HDMI telemetry screen matching the Web Station Console.

    Accepts either a single output path or a list/tuple of output paths so multiple
    splash files (e.g. loading.png and connecting.png) are produced from a single render.
    """
    try:
        output_paths = [output_path] if isinstance(output_path, (str, os.PathLike)) else list(output_path)
        if not output_paths:
            return False

        width = max(640, int(width))
        height = max(480, int(height))
        net = network_details if network_details is not None else get_network_details()

        # Scale proportionally to monitor size (baseline 1600x900 -> 1.0)
        scale = min(width / 1600.0, height / 900.0)
        scale = max(0.55, min(scale, 2.0))
        sp = lambda v: int(round(v * scale))

        # Neutral Carbon Palette (exact match to Web Station Console)
        c_bg = (9, 9, 11)             # #09090b
        c_surface = (17, 17, 19)      # #111113
        c_surface_2 = (24, 24, 27)    # #18181b
        c_inset = (12, 12, 14)        # #0c0c0e
        c_border = (34, 34, 38)       # #222226
        c_border_hi = (46, 46, 52)    # #2e2e34
        c_divider = (27, 27, 31)      # #1b1b1f
        c_text = (244, 244, 245)      # #f4f4f5
        c_text_sec = (161, 161, 170)  # #a1a1aa
        c_text_mut = (113, 113, 122)  # #71717a
        c_accent = (56, 189, 248)     # #38bdf8
        c_online = (34, 197, 94)      # #22c55e

        img = Image.new("RGB", (width, height), color=c_bg)
        draw = ImageDraw.Draw(img)

        # Fonts scaled generously for comfortable TV / monitor readability from across a room
        f_brand = _load_font(_BOLD_FONT_CANDIDATES, sp(38))
        f_brand_sub = _load_font(_REGULAR_FONT_CANDIDATES, sp(34))
        f_ver = _load_font(_REGULAR_FONT_CANDIDATES, sp(22))
        f_status = _load_font(_BOLD_FONT_CANDIDATES, sp(22))
        f_section = _load_font(_BOLD_FONT_CANDIDATES, sp(18))
        f_key = _load_font(_REGULAR_FONT_CANDIDATES, sp(24))
        f_val = _load_font(_BOLD_FONT_CANDIDATES, sp(24))
        f_card_title = _load_font(_BOLD_FONT_CANDIDATES, sp(24))
        f_card_sub = _load_font(_REGULAR_FONT_CANDIDATES, sp(18))
        f_url = _load_font(_BOLD_FONT_CANDIDATES, sp(34))
        f_hint_key = _load_font(_BOLD_FONT_CANDIDATES, sp(18))
        f_hint = _load_font(_REGULAR_FONT_CANDIDATES, sp(18))
        f_footer = _load_font(_REGULAR_FONT_CANDIDATES, sp(20))

        # Large Console Container filling the HDMI screen comfortably
        card_w = int(width * 0.91)
        card_h = int(height * 0.85)
        card_x = (width - card_w) // 2
        card_y = (height - card_h) // 2
        radius = sp(14)
        pad_x = sp(44)

        # Main Panel
        draw.rounded_rectangle(
            [card_x, card_y, card_x + card_w, card_y + card_h],
            radius=radius,
            fill=c_surface,
            outline=c_border,
            width=max(1, sp(1)),
        )

        # --- Top Header Bar ---
        header_h = sp(96)
        header_cy = card_y + header_h // 2
        draw.line(
            [(card_x + 1, card_y + header_h), (card_x + card_w - 1, card_y + header_h)],
            fill=c_divider,
            width=max(1, sp(1)),
        )

        # Brand heading matching "Tonys OpenSurv Pro [v3.0.0]" (no left logo)
        cursor_x = card_x + pad_x

        brand_bold = "Tonys"
        _draw_text_centered_y(draw, cursor_x, header_cy, brand_bold, f_brand, c_text)
        cursor_x += int(draw.textlength(brand_bold, font=f_brand)) + sp(12)

        brand_rest = "OpenSurv Pro"
        _draw_text_centered_y(draw, cursor_x, header_cy, brand_rest, f_brand_sub, c_text_sec)
        cursor_x += int(draw.textlength(brand_rest, font=f_brand_sub)) + sp(20)

        ver_tw = int(draw.textlength(version, font=f_ver))
        ver_pad_x = sp(14)
        ver_h = sp(36)
        ver_w = ver_tw + (ver_pad_x * 2)
        draw.rounded_rectangle(
            [cursor_x, header_cy - ver_h // 2, cursor_x + ver_w, header_cy + ver_h // 2],
            radius=sp(9),
            outline=c_border_hi,
            width=max(1, sp(1)),
        )
        _draw_text_centered_y(draw, cursor_x + ver_pad_x, header_cy, version, f_ver, c_text_mut)

        # Right-side status indicator (clean antialiased dot + label)
        status_label = status_badge.title()
        label_tw = int(draw.textlength(status_label, font=f_status))
        dot_d = sp(13)
        label_x = card_x + card_w - pad_x - label_tw
        dot_cx = label_x - sp(14) - dot_d / 2
        _draw_aa_dot(img, dot_cx, header_cy, dot_d, status_accent)
        _draw_text_centered_y(draw, label_x, header_cy, status_label, f_status, c_text_sec)

        # --- Body Columns ---
        footer_h = sp(72)
        body_top = card_y + header_h
        body_bottom = card_y + card_h - footer_h
        split_x = card_x + int(card_w * 0.49)

        # Vertical hairline divider
        draw.line([(split_x, body_top + sp(24)), (split_x, body_bottom - sp(24))], fill=c_divider, width=1)

        # === LEFT COLUMN: Station Hardware & Network ===
        left_x = card_x + pad_x
        left_right = split_x - sp(36)
        left_w = left_right - left_x
        y = body_top + sp(32)

        draw.text((left_x, y), "STATION & NETWORK", fill=c_text_mut, font=f_section)
        y += sp(42)

        eth_connected = bool(net.get("eth_ip"))
        wifi_connected = bool(net.get("wifi_ip"))
        wifi_ssid_part = f" · {net['wifi_ssid']}" if net.get("wifi_ssid") else ""
        wifi_val = f"{net['wifi_ip']}{wifi_ssid_part}" if wifi_connected else "Disconnected"

        spec_rows = [
            ("Hostname", net.get("hostname") or "unknown", f_val, c_text, None),
            ("Hardware", net.get("model") or "Linux Host", f_val, c_text, None),
            ("Display", f"{width} × {height}", f_val, c_text_sec, None),
            (
                "Ethernet",
                net["eth_ip"] if eth_connected else "Disconnected",
                f_val if eth_connected else f_key,
                c_online if eth_connected else c_text_mut,
                c_online if eth_connected else None,
            ),
            (
                "Wi-Fi",
                wifi_val,
                f_val if wifi_connected else f_key,
                c_online if wifi_connected else c_text_mut,
                c_online if wifi_connected else None,
            ),
        ]

        row_h = max(sp(64), (body_bottom - sp(26) - y) // len(spec_rows))
        for idx, (label, val_str, vfont, vcolor, dot_color) in enumerate(spec_rows):
            row_cy = y + row_h // 2
            _draw_text_centered_y(draw, left_x, row_cy, label, f_key, c_text_mut)

            label_w = int(draw.textlength(label, font=f_key))
            dot_space = (sp(22) if dot_color else 0)
            max_val_w = max(sp(120), left_w - label_w - sp(28) - dot_space)
            clipped_val = _truncate_text(draw, val_str, vfont, max_val_w)
            val_w = int(draw.textlength(clipped_val, font=vfont))
            val_x = left_right - val_w

            if dot_color:
                sd = sp(11)
                _draw_aa_dot(img, val_x - sp(12) - sd / 2, row_cy, sd, dot_color)

            _draw_text_centered_y(draw, val_x, row_cy, clipped_val, vfont, vcolor)

            if idx < len(spec_rows) - 1:
                draw.line([(left_x, y + row_h), (left_right, y + row_h)], fill=c_divider, width=1)
            y += row_h

        # === RIGHT COLUMN: Remote Access Endpoints ===
        right_x = split_x + sp(36)
        right_end = card_x + card_w - pad_x
        right_w = right_end - right_x
        ry = body_top + sp(32)

        draw.text((right_x, ry), "REMOTE MANAGEMENT", fill=c_text_mut, font=f_section)
        ry += sp(42)

        primary_ip = net.get("eth_ip") or net.get("wifi_ip") or net.get("primary_ip") or "127.0.0.1"
        endpoints = [
            ("Tonys OpenSurv Pro Dashboard", "Live status, screen switching & host controls", f"http://{primary_ip}:5000", c_accent),
            ("Tonys OpenSurv Manager", "Visual camera grid & YAML configuration", f"http://{primary_ip}:6453", c_text),
        ]

        box_h = sp(168)
        box_gap = sp(22)
        box_pad_x = sp(28)
        for title, subtitle, url, url_color in endpoints:
            draw.rounded_rectangle(
                [right_x, ry, right_end, ry + box_h],
                radius=sp(10),
                fill=c_inset,
                outline=c_border,
                width=1,
            )
            inner_w = right_w - (box_pad_x * 2)
            draw.text((right_x + box_pad_x, ry + sp(24)), title, fill=c_text, font=f_card_title)
            draw.text(
                (right_x + box_pad_x, ry + sp(58)),
                _truncate_text(draw, subtitle, f_card_sub, inner_w),
                fill=c_text_mut,
                font=f_card_sub,
            )
            draw.text(
                (right_x + box_pad_x, ry + sp(102)),
                _truncate_text(draw, url, f_url, inner_w),
                fill=url_color,
                font=f_url,
            )
            ry += box_h + box_gap

        # Compact keyboard shortcuts line below access boxes
        if ry + sp(34) <= body_bottom - sp(12):
            hint_cy = ry + sp(16)
            hx = right_x
            shortcuts = [("N", "Next"), ("P", "Pause"), ("F1–F12", "Screen"), ("Q", "Quit")]
            for i, (k_label, desc) in enumerate(shortcuts):
                kw = int(draw.textlength(k_label, font=f_hint_key))
                dw = int(draw.textlength(desc, font=f_hint))
                if hx + kw + dw + sp(20) > right_end:
                    break
                _draw_text_centered_y(draw, hx, hint_cy, k_label, f_hint_key, c_text_sec)
                hx += kw + sp(8)
                _draw_text_centered_y(draw, hx, hint_cy, desc, f_hint, c_text_mut)
                hx += dw + sp(18)
                if i < len(shortcuts) - 1 and hx + sp(24) < right_end:
                    _draw_text_centered_y(draw, hx, hint_cy, "·", f_hint, c_border_hi)
                    hx += sp(20)

        # --- Footer Status Bar ---
        footer_top = card_y + card_h - footer_h
        footer_cy = footer_top + footer_h // 2
        draw.line([(card_x + 1, footer_top), (card_x + card_w - 1, footer_top)], fill=c_divider, width=1)

        fd = sp(11)
        fx = card_x + pad_x
        _draw_aa_dot(img, fx + fd / 2, footer_cy, fd, status_accent)

        timestamp_str = datetime.datetime.now().strftime("%Y-%m-%d  %H:%M")
        ts_w = int(draw.textlength(timestamp_str, font=f_footer))
        msg_max_w = max(sp(160), card_w - (pad_x * 2) - fd - sp(36) - ts_w)
        _draw_text_centered_y(
            draw,
            fx + fd + sp(16),
            footer_cy,
            _truncate_text(draw, status_message, f_footer, msg_max_w),
            f_footer,
            c_text_sec,
        )
        _draw_text_centered_y(draw, card_x + card_w - pad_x - ts_w, footer_cy, timestamp_str, f_footer, c_text_mut)

        # Save atomically once, then copy to any additional output paths
        first_out = os.path.abspath(output_paths[0])
        os.makedirs(os.path.dirname(first_out), exist_ok=True)
        tmp_path = f"{first_out}.tmp.png"
        img.save(tmp_path, format="PNG")
        os.replace(tmp_path, first_out)
        logger.info(f"Splash: Startup telemetry image generated at {first_out}")

        for extra_path in output_paths[1:]:
            target = os.path.abspath(extra_path)
            if target == first_out:
                continue
            os.makedirs(os.path.dirname(target), exist_ok=True)
            extra_tmp = f"{target}.tmp.png"
            shutil.copyfile(first_out, extra_tmp)
            os.replace(extra_tmp, target)
            logger.info(f"Splash: Copied startup telemetry image to {target}")

        return True
    except Exception as e:
        logger.error(f"Splash: Error generating startup splash: {e}")
        return False


