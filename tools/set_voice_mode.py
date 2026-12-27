"""Switch voice providers without changing the hosts, LM or model settings."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ai_truck_radio_app.config import CONFIG_PATH, DEFAULT_CONFIG, save_json  # noqa: E402


def select_voice(path: Path, backend: str, *, reuse: bool = False) -> None:
    data = json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {}
    if not isinstance(data, dict):
        raise ValueError("Некорректный формат файла настроек.")
    if backend == "omnivoice":
        if reuse:
            for key in ("omnivoice_python", "omnivoice_hf_home", "omnivoice_hf_hub_cache",
                        "omnivoice_hf_xet_cache", "omnivoice_torch_home"):
                data[key] = DEFAULT_CONFIG[key]
        python = ROOT / str(data.get("omnivoice_python") or DEFAULT_CONFIG["omnivoice_python"])
        if not python.is_file():
            raise FileNotFoundError(f"Не найден Python OmniVoice в {python}")
    data["tts_backend"] = backend
    save_json(path, data)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("backend", choices=("omnivoice", "piper"))
    parser.add_argument("--reuse", action="store_true", help="использовать окружение и кэш OmniVoice в папке радио")
    args = parser.parse_args()
    try:
        select_voice(CONFIG_PATH, args.backend, reuse=args.reuse)
    except (OSError, ValueError) as exc:
        print(f"[ERROR] {exc}")
        return 1
    print(f"[OK] TTS = {args.backend}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
