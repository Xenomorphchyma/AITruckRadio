from __future__ import annotations

import json
import sys
from importlib.metadata import version
from pathlib import Path

if __package__:
    from .omnivoice_render import DEFAULT_MODEL, resolve_omnivoice_model
else:
    from omnivoice_render import DEFAULT_MODEL, resolve_omnivoice_model


def main() -> int:
    failed = False
    print("[probe] python:", sys.version)
    root = Path(__file__).resolve().parents[1]
    path = root / "config.json"
    try:
        cfg = json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {}
        if not isinstance(cfg, dict):
            raise ValueError("Settings must be an object")
    except (OSError, ValueError) as exc:
        print("[probe] Cannot read config.json:", exc)
        return 1
    model = str(cfg.get("omnivoice_model") or DEFAULT_MODEL)
    hub = root / str(cfg.get("omnivoice_hf_hub_cache") or ".hf_cache/hub")
    resolved = resolve_omnivoice_model(model, hub)
    print("[probe] model:", resolved)
    if resolved == DEFAULT_MODEL:
        print("[probe] No complete local main snapshot. Run preload_omnivoice_model.bat before offline use.")
    try:
        import torch

        print("[probe] torch:", torch.__version__)
        print("[probe] cuda_available:", torch.cuda.is_available())
        if torch.cuda.is_available():
            print("[probe] cuda_device:", torch.cuda.get_device_name(0))
        elif str(cfg.get("omnivoice_device", "auto")).startswith("cuda"):
            failed = True
            print("[probe] CUDA requested but unavailable. Select auto or cpu in the radio settings.")
    except Exception as exc:
        failed = True
        print("[probe] torch import failed:", repr(exc))

    try:
        import soundfile

        _ = soundfile
        print("[probe] soundfile: OK")
    except Exception as exc:
        failed = True
        print("[probe] soundfile import failed:", repr(exc))

    try:
        import omnivoice

        print("[probe] omnivoice:", version("omnivoice"), getattr(omnivoice, "__file__", "<unknown>"))
    except Exception as exc:
        failed = True
        print("[probe] omnivoice import failed:", repr(exc))

    if failed:
        print("[probe] FAILED: check the selected device and installed packages.")
        return 1
    print("[probe] OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
