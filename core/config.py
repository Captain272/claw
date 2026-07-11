"""
Config loader for Claw Core.

Search order (REVAMP A3 — single-app packaging):
  1. ~/.claw/config.yaml   — the user's install config (packaged builds)
  2. <repo>/config.yaml    — dev fallback (this checkout)

A dev checkout keeps working unchanged: the repo config.yaml stays authoritative
until a ~/.claw/config.yaml exists — we never create one when the repo config is
present. On a packaged fresh install (neither file exists) the first run writes
~/.claw/config.yaml from the bundled default template (core/default_config.yaml)
so Settings/users have a real file to edit.
"""
import os
import pathlib
import functools

try:
    import yaml
except ImportError:  # pragma: no cover
    yaml = None

ROOT = pathlib.Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config.yaml"                                  # dev fallback
DEFAULT_TEMPLATE = pathlib.Path(__file__).resolve().parent / "default_config.yaml"


def user_config_path():
    """~/.claw/config.yaml — resolved at call time so HOME overrides work."""
    return pathlib.Path(os.path.expanduser("~/.claw/config.yaml"))


def config_path():
    """
    The config file to load, per the search order above. When neither exists
    (packaged fresh install), writes the user copy from the bundled template
    and returns it.
    """
    user = user_config_path()
    if user.exists():
        return user
    if CONFIG_PATH.exists():
        return CONFIG_PATH
    # first run of a packaged install: seed the user config from the template
    user.parent.mkdir(parents=True, exist_ok=True)
    user.write_text(DEFAULT_TEMPLATE.read_text())
    return user


def _expand(value):
    """Recursively expand ~ and env vars in string values."""
    if isinstance(value, str):
        return os.path.expanduser(os.path.expandvars(value))
    if isinstance(value, list):
        return [_expand(v) for v in value]
    if isinstance(value, dict):
        return {k: _expand(v) for k, v in value.items()}
    return value


@functools.lru_cache(maxsize=1)
def load():
    if yaml is None:
        raise RuntimeError("PyYAML is required: pip install pyyaml")
    data = yaml.safe_load(config_path().read_text())
    return _expand(data)


def get(key, default=None):
    return load().get(key, default)
