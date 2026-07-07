"""
Credential loader. Reads keys from the process env first, then the project .env.
Keeps all provider keys in one place so the fallback chain can fetch them by name.
"""
import os
import pathlib
import functools

_ENV_FILE = pathlib.Path(__file__).resolve().parent.parent / ".env"


@functools.lru_cache(maxsize=1)
def _dotenv():
    out = {}
    if _ENV_FILE.exists():
        for line in _ENV_FILE.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def get(name, default=None):
    """One key by env-var name. Env overrides .env."""
    return os.environ.get(name) or _dotenv().get(name) or default


def get_keys(name):
    """
    A provider's key(s) as a list. Supports a single var holding comma-separated
    keys (e.g. two OpenRouter keys) and a `<NAME>_2` sibling.
    """
    keys = []
    raw = get(name)
    if raw:
        keys += [k.strip() for k in raw.split(",") if k.strip()]
    raw2 = get(name + "_2")
    if raw2:
        keys += [k.strip() for k in raw2.split(",") if k.strip()]
    return keys
