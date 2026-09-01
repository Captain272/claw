"""
Config loader for Claw Core.

Search order (REVAMP A3 — single-app packaging):
  0. $CLAW_CONFIG          — explicit override (a bench/eval run boots a core with
                             its own config; it must not edit the user's)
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

    $CLAW_CONFIG wins over everything. It is how bench/ boots a core with
    `brain_mode: agentic` (or a different model) WITHOUT rewriting the config the
    user's real Claw.app is serving from — an A/B run must never mutate the app
    under test. Ignored if it points at a file that isn't there, so a stale export
    in a shell degrades to normal behaviour instead of a crash.
    """
    override = os.environ.get("CLAW_CONFIG")
    if override:
        p = pathlib.Path(os.path.expanduser(override))
        if p.exists():
            return p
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


def _deep_merge(base, patch):
    for k, v in patch.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _deep_merge(base[k], v)
        else:
            base[k] = v
    return base


def update(patch):
    """Deep-merge `patch` into the ACTIVE config file and persist it.

    Writes to config_path() — the file that actually wins the search order, which
    on an installed machine is ~/.claw/config.yaml, NOT the repo's config.yaml.
    Editing the repo copy there would look like it worked and change nothing.

    Re-reads from disk rather than from load()'s cache so a concurrent edit isn't
    clobbered, then busts the cache so the next load() sees the new value.
    """
    if yaml is None:
        raise RuntimeError("PyYAML is required: pip install pyyaml")
    path = config_path()
    raw = yaml.safe_load(path.read_text()) or {}
    _deep_merge(raw, patch)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(yaml.safe_dump(raw, sort_keys=False, allow_unicode=True))
    tmp.replace(path)            # atomic: never leave a half-written config
    load.cache_clear()
    return raw
