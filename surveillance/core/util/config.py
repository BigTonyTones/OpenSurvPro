import os
import yaml

# Resolve base directory (surveillance/ in repo, or /home/opensurv/lib when installed)
BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def resolve_config_path(filename):
    """Locate a config file across installed, repo, and /etc/opensurv locations."""
    candidates = [
        os.path.abspath(os.path.join(BASE_DIR, "..", "etc", filename)),
        os.path.join(BASE_DIR, "etc", filename),
        os.path.join("/etc/opensurv", filename),
    ]
    for path in candidates:
        if os.path.isfile(path):
            return path
    return candidates[0]


def resolve_asset_path(rel_path):
    """Resolve an asset path relative to BASE_DIR if not already absolute."""
    if os.path.isabs(rel_path):
        return rel_path
    candidate = os.path.join(BASE_DIR, rel_path)
    if os.path.exists(candidate):
        return candidate
    return rel_path


def resolve_logs_dir():
    """Locate the logs directory matching the active layout (installed vs repo)."""
    installed_etc = os.path.abspath(os.path.join(BASE_DIR, "..", "etc"))
    if os.path.isdir(installed_etc):
        return os.path.abspath(os.path.join(BASE_DIR, "..", "logs"))
    return os.path.join(BASE_DIR, "logs")


def get_local_version():
    """Read local version from version.txt across installed and repo layouts."""
    candidates = [
        os.path.join(BASE_DIR, "version.txt"),
        os.path.abspath(os.path.join(BASE_DIR, "..", "version.txt")),
    ]
    for path in candidates:
        if os.path.isfile(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    ver = f.read().strip()
                    if ver:
                        return ver
            except OSError:
                pass
    return "3.0.0"


# Separate config.py so it can be imported as global config without passing to every class
_general_cfg_path = resolve_config_path("general.yml")
try:
    with open(_general_cfg_path, "r", encoding="utf-8") as ymlfile:
        cfg = yaml.safe_load(ymlfile) or {}
except FileNotFoundError:
    cfg = {}
