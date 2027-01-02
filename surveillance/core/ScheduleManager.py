import datetime
import logging
import os
import re
import threading
import time
import uuid
import yaml

from .util.config import resolve_config_path

logger = logging.getLogger("l_default")

_TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


def _parse_hhmm(value, default="00:00"):
    if isinstance(value, str):
        val = value.strip()
        m = _TIME_RE.match(val)
        if m:
            return int(m.group(1)) * 60 + int(m.group(2)), val
    m = _TIME_RE.match(default)
    return int(m.group(1)) * 60 + int(m.group(2)), default


def _normalize_days(raw_days):
    if not isinstance(raw_days, list):
        return [0, 1, 2, 3, 4, 5, 6]
    days = []
    for d in raw_days:
        try:
            di = int(d)
            if 0 <= di <= 6 and di not in days:
                days.append(di)
        except (TypeError, ValueError):
            continue
    return sorted(days)


def _normalize_screens(raw_screens):
    if not isinstance(raw_screens, list):
        return []
    screens = []
    for s in raw_screens:
        try:
            si = int(s)
            if si >= 0 and si not in screens:
                screens.append(si)
        except (TypeError, ValueError):
            continue
    return screens


def _normalize_timeout(val, default=60):
    if val is None or val == "":
        return default
    try:
        return max(0, min(86400, int(val)))
    except (TypeError, ValueError):
        return default


def _normalize_rule(raw):
    if not isinstance(raw, dict):
        return None
    rule_id = str(raw.get("id") or f"rule_{uuid.uuid4().hex[:8]}").strip()
    name = str(raw.get("name") or "Untitled Rule").strip()[:64]
    enabled = bool(raw.get("enabled", True))
    days = _normalize_days(raw.get("days"))
    _, start_str = _parse_hhmm(raw.get("start_time"), "08:00")
    _, end_str = _parse_hhmm(raw.get("end_time"), "18:00")

    raw_mon = raw.get("monitor_index")
    monitor_index = None
    if raw_mon is not None and raw_mon != "":
        try:
            mi = int(raw_mon)
            if mi >= 0:
                monitor_index = mi
        except (TypeError, ValueError):
            monitor_index = None

    action = str(raw.get("action") or "screens").strip().lower()
    if action not in ("screens", "deactivate"):
        action = "screens"

    screens = _normalize_screens(raw.get("screens")) if action == "screens" else []
    show_standby_message = bool(raw.get("show_standby_message", True)) if action == "deactivate" else False
    allow_touch_override = bool(raw.get("allow_touch_override", False)) if action == "deactivate" else False
    touch_override_timeout = _normalize_timeout(raw.get("touch_override_timeout"), 60) if action == "deactivate" else 60

    return {
        "id": rule_id,
        "name": name,
        "enabled": enabled,
        "days": days,
        "start_time": start_str,
        "end_time": end_str,
        "monitor_index": monitor_index,
        "action": action,
        "screens": screens,
        "show_standby_message": show_standby_message,
        "allow_touch_override": allow_touch_override,
        "touch_override_timeout": touch_override_timeout,
    }


def _rule_matches_now(rule, now_dt):
    """Return True if an enabled rule covers the given datetime."""
    if not rule.get("enabled", True):
        return False
    days = rule.get("days") or []
    if not days:
        return False

    start_min, _ = _parse_hhmm(rule.get("start_time"), "00:00")
    end_min, _ = _parse_hhmm(rule.get("end_time"), "00:00")
    now_min = now_dt.hour * 60 + now_dt.minute
    weekday = now_dt.weekday()  # 0=Mon .. 6=Sun

    if start_min == end_min:
        # 24-hour window on selected days
        return weekday in days
    if start_min < end_min:
        # Same-day window [start, end)
        return (weekday in days) and (start_min <= now_min < end_min)
    # Overnight window: e.g. 22:00 -> 06:00
    prev_weekday = (weekday - 1) % 7
    return (weekday in days and now_min >= start_min) or (prev_weekday in days and now_min < end_min)


class ScheduleManager:
    """Loads, persists, and evaluates display schedule rules and manual standby state."""

    def __init__(self, config_path=None):
        self.config_path = config_path or resolve_config_path("schedule.yml")
        self._lock = threading.RLock()
        self.enabled = False
        self.manual_standby = False
        self.show_standby_message = True
        self.allow_touch_override = False
        self.touch_override_timeout = 60
        self.rules = []
        self._overridden_rules = {}
        self._manual_override_until = None
        self.load()

    def load(self):
        with self._lock:
            if not os.path.isfile(self.config_path):
                logger.info(f"ScheduleManager: {self.config_path} not found; using empty schedule")
                self.enabled = False
                self.manual_standby = False
                self.show_standby_message = True
                self.allow_touch_override = False
                self.touch_override_timeout = 60
                self.rules = []
                return

            try:
                with open(self.config_path, "r", encoding="utf-8") as f:
                    data = yaml.safe_load(f) or {}
                self.enabled = bool(data.get("enabled", False))
                self.manual_standby = bool(data.get("manual_standby", False))
                self.show_standby_message = bool(data.get("show_standby_message", True))
                self.allow_touch_override = bool(data.get("allow_touch_override", False))
                self.touch_override_timeout = _normalize_timeout(data.get("touch_override_timeout"), 60)
                raw_rules = data.get("rules") or []
                self.rules = [r for r in (_normalize_rule(item) for item in raw_rules) if r is not None]
                logger.info(
                    f"ScheduleManager: Loaded {len(self.rules)} rule(s) "
                    f"(enabled={self.enabled}, manual_standby={self.manual_standby})"
                )
            except Exception as e:
                logger.error(f"ScheduleManager: Failed to load {self.config_path}: {e}")

    def save(self):
        with self._lock:
            parent = os.path.dirname(self.config_path)
            if parent:
                os.makedirs(parent, exist_ok=True)
            payload = {
                "enabled": bool(self.enabled),
                "manual_standby": bool(self.manual_standby),
                "show_standby_message": bool(self.show_standby_message),
                "allow_touch_override": bool(self.allow_touch_override),
                "touch_override_timeout": int(self.touch_override_timeout),
                "rules": list(self.rules),
            }
            tmp_path = f"{self.config_path}.tmp"
            with open(tmp_path, "w", encoding="utf-8") as f:
                yaml.safe_dump(payload, f, sort_keys=False, default_flow_style=False)
            os.replace(tmp_path, self.config_path)

    def update_config(
        self,
        enabled=None,
        manual_standby=None,
        show_standby_message=None,
        allow_touch_override=None,
        touch_override_timeout=None,
        rules=None,
    ):
        with self._lock:
            if enabled is not None:
                self.enabled = bool(enabled)
            if manual_standby is not None:
                self.manual_standby = bool(manual_standby)
                self._manual_override_until = None
            if show_standby_message is not None:
                self.show_standby_message = bool(show_standby_message)
            if allow_touch_override is not None:
                self.allow_touch_override = bool(allow_touch_override)
            if touch_override_timeout is not None:
                self.touch_override_timeout = _normalize_timeout(touch_override_timeout, 60)
            if rules is not None:
                self.rules = [r for r in (_normalize_rule(item) for item in rules) if r is not None]
            self._overridden_rules.clear()
            self.save()
            return self.get_config()

    def set_touch_override(self, monitor_index, now=None):
        """Temporarily override manual standby or the currently active deactivate rule for a monitor."""
        now_dt = now or datetime.datetime.now()
        with self._lock:
            if self.manual_standby:
                if self.touch_override_timeout > 0:
                    self._manual_override_until = time.monotonic() + self.touch_override_timeout
                else:
                    self._manual_override_until = None
                    self.manual_standby = False
                    self.save()
                return
            if not self.enabled:
                return
            for rule in self.rules:
                r_mon = rule.get("monitor_index")
                if r_mon is not None and r_mon != monitor_index:
                    continue
                if _rule_matches_now(rule, now_dt):
                    if rule["action"] == "deactivate":
                        timeout = _normalize_timeout(rule.get("touch_override_timeout"), 60)
                        expires_at = (time.monotonic() + timeout) if timeout > 0 else None
                        self._overridden_rules[monitor_index] = {
                            "rule_id": rule["id"],
                            "expires_at": expires_at,
                        }
                    return

    def set_enabled(self, enabled):
        return self.update_config(enabled=bool(enabled))

    def set_manual_standby(self, standby):
        return self.update_config(manual_standby=bool(standby))

    def get_config(self):
        with self._lock:
            return {
                "enabled": self.enabled,
                "manual_standby": self.manual_standby,
                "show_standby_message": self.show_standby_message,
                "allow_touch_override": self.allow_touch_override,
                "touch_override_timeout": self.touch_override_timeout,
                "rules": [dict(r) for r in self.rules],
            }

    def evaluate_for_monitor(self, monitor_index, now=None):
        """Return desired display state for a given monitor index."""
        now_dt = now or datetime.datetime.now()
        now_mono = time.monotonic()
        with self._lock:
            if self.manual_standby:
                if self._manual_override_until is not None:
                    if now_mono < self._manual_override_until:
                        return {
                            "deactivated": False,
                            "show_standby_message": False,
                            "allow_touch_override": False,
                            "override_remaining": max(0, int(round(self._manual_override_until - now_mono))),
                            "allowed_screens": None,
                            "active_rule": None,
                            "reason": "touch_override",
                        }
                    self._manual_override_until = None
                return {
                    "deactivated": True,
                    "show_standby_message": self.show_standby_message,
                    "allow_touch_override": self.allow_touch_override,
                    "override_remaining": None,
                    "allowed_screens": None,
                    "active_rule": None,
                    "reason": "manual_standby",
                }

            if not self.enabled:
                self._overridden_rules.pop(monitor_index, None)
                return {
                    "deactivated": False,
                    "show_standby_message": False,
                    "allow_touch_override": False,
                    "override_remaining": None,
                    "allowed_screens": None,
                    "active_rule": None,
                    "reason": "schedule_disabled",
                }

            for rule in self.rules:
                r_mon = rule.get("monitor_index")
                if r_mon is not None and r_mon != monitor_index:
                    continue
                if _rule_matches_now(rule, now_dt):
                    if rule["action"] == "deactivate":
                        ov = self._overridden_rules.get(monitor_index)
                        if isinstance(ov, dict) and ov.get("rule_id") == rule["id"]:
                            exp = ov.get("expires_at")
                            if exp is None or now_mono < exp:
                                return {
                                    "deactivated": False,
                                    "show_standby_message": False,
                                    "allow_touch_override": False,
                                    "override_remaining": max(0, int(round(exp - now_mono))) if exp is not None else None,
                                    "allowed_screens": None,
                                    "active_rule": dict(rule),
                                    "reason": "touch_override",
                                }
                            self._overridden_rules.pop(monitor_index, None)
                        return {
                            "deactivated": True,
                            "show_standby_message": bool(rule.get("show_standby_message", True)),
                            "allow_touch_override": bool(rule.get("allow_touch_override", False)),
                            "override_remaining": None,
                            "allowed_screens": None,
                            "active_rule": dict(rule),
                            "reason": "scheduled_deactivate",
                        }
                    self._overridden_rules.pop(monitor_index, None)
                    allowed = list(rule["screens"]) if rule.get("screens") else None
                    return {
                        "deactivated": False,
                        "show_standby_message": False,
                        "allow_touch_override": False,
                        "override_remaining": None,
                        "allowed_screens": allowed,
                        "active_rule": dict(rule),
                        "reason": "scheduled_screens",
                    }

            self._overridden_rules.pop(monitor_index, None)
            return {
                "deactivated": False,
                "show_standby_message": False,
                "allow_touch_override": False,
                "override_remaining": None,
                "allowed_screens": None,
                "active_rule": None,
                "reason": "default",
            }

    def get_status(self, num_monitors=1, now=None):
        now_dt = now or datetime.datetime.now()
        with self._lock:
            per_monitor = []
            for idx in range(max(1, num_monitors)):
                st = self.evaluate_for_monitor(idx, now=now_dt)
                per_monitor.append({
                    "monitor_index": idx,
                    "deactivated": st["deactivated"],
                    "show_standby_message": st["show_standby_message"],
                    "allow_touch_override": st["allow_touch_override"],
                    "override_remaining": st["override_remaining"],
                    "allowed_screens": st["allowed_screens"],
                    "active_rule": st["active_rule"],
                    "reason": st["reason"],
                })

            primary = per_monitor[0] if per_monitor else {}
            return {
                "enabled": self.enabled,
                "manual_standby": self.manual_standby,
                "show_standby_message": self.show_standby_message,
                "allow_touch_override": self.allow_touch_override,
                "touch_override_timeout": self.touch_override_timeout,
                "override_remaining": primary.get("override_remaining"),
                "rules_count": len(self.rules),
                "rules": [dict(r) for r in self.rules],
                "active_rule": primary.get("active_rule"),
                "reason": primary.get("reason", "default"),
                "per_monitor": per_monitor,
                "server_time": now_dt.strftime("%H:%M"),
                "server_day": now_dt.weekday(),
            }
