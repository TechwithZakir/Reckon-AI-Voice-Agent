"""Read the tenant config. A file can start from another with `extends: other.yaml` (a path relative to the file) and change only what differs:
dictionaries are merged key by key, anything else (a list, a number, a string) replaces the base value. This keeps a real deployment's file to a few lines
instead of a copy of the whole demo config that drifts.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml

DEFAULT = "config/demo-co.yaml"


def _merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in over.items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def load_config(path: str | os.PathLike | None = None, _seen: tuple[Path, ...] = ()) -> dict[str, Any]:
    p = Path(path or os.environ.get("TENANT_CONFIG", DEFAULT)).resolve()
    if p in _seen:
        raise ValueError(f"config files extend each other in a circle: {' -> '.join(x.name for x in (*_seen, p))}")
    if len(_seen) >= 5:
        raise ValueError("config files extend each other more than 5 levels deep")
    cfg = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    if not isinstance(cfg, dict):
        raise ValueError(f"{p} must contain a mapping at the top level")
    parent = cfg.pop("extends", None)
    result = _merge(load_config(p.parent / parent, (*_seen, p)), cfg) if parent else cfg
    if not _seen:  # the file asked for is the outermost one: its language choice becomes the starting default of the console settings
        from .appsettings import apply_config_defaults
        apply_config_defaults(result)
    return result
