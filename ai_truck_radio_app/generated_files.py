"""Remove only files created by the radio, never arbitrary user directories."""
from __future__ import annotations

from pathlib import Path

from ai_truck_radio_app.config import log


def clean_speech_cache(cache_dir: Path) -> dict[str, int]:
    patterns = {
        "spoken": ("host_*.mp3", "dialogue_*.mp3"),
        "tmp": ("host_*.wav", "host_*.txt", "concat_*.txt", "sapi_*.ps1"),
    }
    root = cache_dir.resolve()
    removed = errors = 0
    for folder, names in patterns.items():
        directory = root / folder
        try:
            # A symlink/junction in the cache must not redirect cleanup.
            if directory.resolve() != directory or not directory.is_dir():
                continue
            for item in directory.iterdir():
                if not any(item.match(name) for name in names):
                    continue
                try:
                    if item.is_file() and not item.is_symlink():
                        item.unlink()
                        removed += 1
                except OSError as exc:
                    errors += 1
                    log(f"Не удалось удалить {item.name}: {exc}")
        except OSError as exc:
            errors += 1
            log(f"Не удалось очистить {directory}: {exc}")
    result = {"files": removed, "dirs": 0}
    if errors:
        result["errors"] = errors
    return result
