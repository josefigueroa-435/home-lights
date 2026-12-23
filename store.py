"""Files the app keeps in its data folder (never shipped, never in git).

    data/lights.json    homes, lights, rooms and the Bluetooth mesh key (from cloud.homes_to_config)
    data/scenes.json    scenes the user saved
    data/settings.json  window size, chosen home

The data folder can be moved (settings "data_dir") but defaults to <app>/data.
"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
DEFAULT_DATA = APP_DIR / "data"

# Built-in scenes are just starting points picked for comfort, not values from a source.
# temp: 0 = warmest, 100 = coolest the bulb can do.
BUILTIN_SCENES = [
    {"name": "Bright", "on": True, "brightness": 100, "temp": 70,
     "note": "Full brightness, neutral-cool white."},
    {"name": "Reading", "on": True, "brightness": 80, "temp": 50, "note": "Bright, neutral white."},
    {"name": "Relax", "on": True, "brightness": 40, "temp": 10, "note": "Dim, warm white."},
    {"name": "Night light", "on": True, "brightness": 5, "temp": 0, "note": "Very dim, warmest white."},
]


def _atomic_write(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


SECRET_KEYS = {"password", "access_token", "refresh_token", "authorize", "two_factor"}


def _secret_keys(obj) -> set:
    found = set()
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in SECRET_KEYS:
                found.add(k)
            found |= _secret_keys(v)
    elif isinstance(obj, list):
        for v in obj:
            found |= _secret_keys(v)
    return found


def _read(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


class Store:
    def __init__(self, data_dir: Path | str | None = None):
        self.data_dir = Path(data_dir) if data_dir else DEFAULT_DATA
        self.data_dir.mkdir(parents=True, exist_ok=True)

    # ---- account / lights
    @property
    def lights_file(self) -> Path:
        return self.data_dir / "lights.json"

    def load_config(self) -> dict | None:
        cfg = _read(self.lights_file, None)
        if not isinstance(cfg, dict) or not cfg.get("homes"):
            return None
        return cfg

    def save_config(self, cfg: dict) -> None:
        bad = _secret_keys(cfg)
        if bad:   # homes_to_config never includes these; refuse if that ever changes
            raise ValueError(f"refusing to save account secrets: {', '.join(sorted(bad))}")
        _atomic_write(self.lights_file, cfg)

    def forget_config(self) -> None:
        try:
            self.lights_file.unlink()
        except FileNotFoundError:
            pass

    # ---- settings
    def load_settings(self) -> dict:
        s = _read(self.data_dir / "settings.json", {})
        return s if isinstance(s, dict) else {}

    def save_settings(self, s: dict) -> None:
        _atomic_write(self.data_dir / "settings.json", s)

    # ---- scenes
    def user_scenes(self) -> list[dict]:
        s = _read(self.data_dir / "scenes.json", [])
        return [x for x in s if isinstance(x, dict) and x.get("name")] if isinstance(s, list) else []

    def all_scenes(self) -> list[dict]:
        return [dict(x, builtin=True) for x in BUILTIN_SCENES] + self.user_scenes()

    def save_scene(self, scene: dict) -> None:
        scenes = [x for x in self.user_scenes() if x["name"] != scene["name"]]
        scenes.append(scene)
        _atomic_write(self.data_dir / "scenes.json", scenes)

    def delete_scene(self, name: str) -> None:
        _atomic_write(self.data_dir / "scenes.json", [x for x in self.user_scenes() if x["name"] != name])
