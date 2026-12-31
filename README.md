# Tonys OpenSurv Pro

**v3.0.0** · [GUI Editor](https://github.com/BigTonyTones/Tonys-OpenSurv-Gui-Editor) · [Issues](https://github.com/BigTonyTones/OpenSurvPro/issues) · [Buy Me a Coffee](https://buymeacoffee.com/tonytones)

A lightweight RTSP/HTTP camera display station for Raspberry Pi and Linux, forked from [OpenSurv](https://github.com/OpenSurv/OpenSurv). It turns a Pi hooked up to an HDMI monitor or TV into a dedicated 24/7 camera wall with a web dashboard and drag-and-drop layout editor.

![Tonys OpenSurv Manager - Camera Streams](assets/manager-streams.jpg)

![Tonys OpenSurv Manager - Drag-and-Drop Layout Editor](assets/manager-layout-editor.jpg)

## Quick Install

Tested on Raspberry Pi OS (Debian 12/13) and Ubuntu/Debian x64:

```bash
git clone https://github.com/BigTonyTones/OpenSurvPro.git && cd OpenSurvPro && sudo ./install.sh
```

Once installed, open:
- **Station Dashboard**: `http://<device-ip>:5000`
- **Layout GUI Editor**: `http://<device-ip>:6453`

## What's Included

- **Web Dashboard (`:5000`)**: Live camera status, screen switching, pause/resume rotation, service restart, host reboot, live logs, and one-click GitHub updates for both OpenSurv Pro and the GUI Editor.
- **GUI Layout Editor (`:6453`)**: Built-in [Tonys OpenSurv Manager](https://github.com/BigTonyTones/Tonys-OpenSurv-Gui-Editor) for building and editing camera grids visually without hand-editing YAML.
- **Low-CPU Playback**: Automatically picks tuned `mpv` decoding and video output flags for your hardware (`--hwdec=auto-safe` on desktop/server Linux, `x11egl` + bilinear scaling on Raspberry Pi), with low-latency untimed video and bounded audio sync.
- **Reliable Reconnects**: Handles Blue Iris 60s RTSP rollovers in place, uses `RTSP DESCRIBE` + 3-strike hysteresis so brief UniFi Protect/NVR hiccups don't blank healthy feeds, and leaves working cameras untouched if another camera drops.
- **Multi-Screen & Multi-Monitor**: Auto-detects connected displays, rotates between camera screens on a timer, supports `90°` portrait layouts, and shows an HDMI status screen with the device IP when cameras are connecting or unreachable.

## Configuration

Configs live in `/etc/opensurv/`:

- `general.yml` — global options, probe intervals, and web settings
- `monitor1.yml` — screens and camera feeds for the primary display
- `monitor2.yml` — secondary display (if connected)

## Keyboard Shortcuts

| Key | Action |
| --- | --- |
| `n` / `Space` | Next screen |
| `p` | Pause / resume rotation |
| `F1` – `F12` | Jump to a specific screen |
| `q` | Stop OpenSurv |

## Troubleshooting

- **Main log**: `/home/opensurv/logs/main.log`
- **Boot / X11 log**: `/home/opensurv/logs/daemon.log`
- **GUI Editor log**: `/home/opensurv/logs/gui_editor.log`
- **JSON status**: `http://<device-ip>:5000/api/status`
- **Start / Stop display**: `sudo systemctl start lightdm` / `sudo systemctl stop lightdm`

## Credits & License

Forked from [OpenSurv](https://github.com/OpenSurv/OpenSurv) and licensed under the [GNU General Public License v2.0](LICENSE).
