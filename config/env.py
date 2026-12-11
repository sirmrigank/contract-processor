"""Small env-var parsing helpers so settings.py stays declarative.

Centralising casting here avoids repeating ``os.environ.get(..., "x") == "1"``
style boilerplate, and gives one place to fix parsing bugs.
"""
import os

from dotenv import load_dotenv

load_dotenv()


def env_str(key: str, default: str = "") -> str:
    return os.environ.get(key, default)


def env_bool(key: str, default: bool = False) -> bool:
    raw = os.environ.get(key)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def env_int(key: str, default: int) -> int:
    raw = os.environ.get(key)
    if raw is None or raw == "":
        return default
    return int(raw)


def env_float(key: str, default: float) -> float:
    raw = os.environ.get(key)
    if raw is None or raw == "":
        return default
    return float(raw)


def env_list(key: str, default: list[str] | None = None, sep: str = ",") -> list[str]:
    raw = os.environ.get(key)
    if raw is None or raw == "":
        return default or []
    return [item.strip() for item in raw.split(sep) if item.strip()]
