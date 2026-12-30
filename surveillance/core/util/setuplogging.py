import logging
import logging.config
import os
import yaml

try:
    from .config import resolve_config_path, resolve_logs_dir
except ImportError:
    from config import resolve_config_path, resolve_logs_dir


def setup_logging(logfilepath=None, loggername=None):
    logs_dir = resolve_logs_dir()
    os.makedirs(logs_dir, exist_ok=True)

    logging_cfg_path = resolve_config_path("logging.yml")
    with open(logging_cfg_path, "r", encoding="utf-8") as ymlfile:
        logcfg = yaml.safe_load(ymlfile)

    if logfilepath is not None:
        resolved_log_path = logfilepath
        if not os.path.isabs(resolved_log_path):
            resolved_log_path = os.path.join(logs_dir, os.path.basename(resolved_log_path))
        logcfg["handlers"]["h_rotfile"]["filename"] = resolved_log_path
    else:
        default_filename = logcfg["handlers"]["h_rotfile"].get("filename", "main.log")
        if not os.path.isabs(default_filename):
            logcfg["handlers"]["h_rotfile"]["filename"] = os.path.join(
                logs_dir, os.path.basename(default_filename)
            )

    target_dir = os.path.dirname(os.path.abspath(logcfg["handlers"]["h_rotfile"]["filename"]))
    os.makedirs(target_dir, exist_ok=True)

    logging.config.dictConfig(logcfg)

    if loggername is None:
        loggername = "l_default"

    return logging.getLogger(loggername)

