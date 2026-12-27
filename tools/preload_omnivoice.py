"""Fetch the default model only when it is not yet available locally."""
from __future__ import annotations

from pathlib import Path

from omnivoice_render import DEFAULT_MODEL, ensure_omnivoice_model


def main() -> int:
    hub = Path(__file__).resolve().parents[1] / ".hf_cache" / "hub"
    path = ensure_omnivoice_model(DEFAULT_MODEL, hub)
    print(f"[OmniVoice] {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
