# AI Truck Radio

[Инструкция на русском языке](README_RU.md) · [Quick start](#quick-start-on-windows) · [Documentation](#documentation)

[![Quality](https://github.com/Xenomorphchyma/AITruckRadio/actions/workflows/quality.yml/badge.svg?branch=main)](https://github.com/Xenomorphchyma/AITruckRadio/actions/workflows/quality.yml) · [MIT license](LICENSE)

Turn your music library into a radio station for **Euro Truck Simulator 2**, your browser or any player that accepts an MP3 stream. The station keeps playing when you disconnect. Tune back in and you’ll hear whatever is on air.

Start with music alone, then add hosts who introduce tracks, read the news or chat between songs.

**The web panel and default host dialogue are in Russian.** The steps below include English translations of the controls.

![AI Truck Radio on Windows showing the current song, the next three tracks and the station controls in a sample broadcast](docs/radio-panel.png)

## Quick start on Windows

On Windows 10 or 11, install **Python 3.13**, **FFmpeg** and **FFprobe**. Add them to `PATH`. You can play music without any AI models.

1. Choose **Code → Download ZIP** and extract the archive. Put a few MP3 or FLAC files in the `music` folder next to `setup_windows.bat`. Create the folder if needed.
2. Open Command Prompt (`cmd.exe`) in the project folder. Run each command in turn and leave the last one running.

   ```bat
   ffmpeg -version
   ffprobe -version
   setup_windows.bat
   run_radio.bat
   ```

3. Open the [control panel](http://127.0.0.1:8765/). In **Голос** (Voice), set **Движок озвучки** (Speech engine) to **Выключено** (Off) or **Windows SAPI** for a system voice. Click **Сохранить голос** (Save voice settings).
4. To skip the default news download, open **Музыка** (Music) → **Новости и проверка** (News and verification), uncheck **Собирать новости из интернета** (Fetch news online) and click **Сохранить** (Save).
5. Go to **Эфир** (On air), select **Live** and click **Включить эфир** (Start broadcast). Press **▶** at the bottom of the panel or open the [MP3 stream](http://127.0.0.1:8765/stream.mp3) in a player.

Click **Выключить эфир** (Stop broadcast) to take the station off air. Press `Ctrl+C` in Command Prompt to shut down the server.

## Listen in Euro Truck Simulator 2

Keep the station running on the same PC as the game. Run `print_ets2_line.bat` and copy the station entry into the game’s radio list. Replace `999` in `stream_data[999]` with the index of the entry you’re editing. The script leaves the game files untouched.

## Choose how to run a show

| Mode | How it works |
| --- | --- |
| **Live** | The station prepares the next segment while a song plays. If a host announces a track, the station reserves it to play next. |
| **Плановый** (Planned) | Open **План** (Show plan) to generate a show in advance. Reorder segments, edit the hosts’ lines and listen to a new recording before it airs. |

In **Ведущие** (Hosts), choose who opens the show and how often each person joins a conversation. Add your own greetings in `data/greetings.txt` and news items in `data/news.txt`. FFmpeg mixes the music, voices, jingles and background audio.

## Add AI hosts

**LM Studio writes the dialogue.** Load a text model in LM Studio and start its local server. Under **Система** (System) → **LM Studio**, click **Проверить LM Studio** (Check LM Studio), choose the model and click **Сохранить систему** (Save system settings). The default endpoint is `http://127.0.0.1:1234/v1`. If the model is unavailable, the station can use preset lines.

**OmniVoice reads the lines aloud.** This is the default speech engine. You can [reuse an existing installation](docs/OMNIVOICE_REUSE_ENV_RU.md) or install it separately. For a new installation, install Python 3.10 alongside Python 3.13, stop the radio server and run these commands. The voice test downloads the model on first use and works without a voice sample.

```bat
scripts\omnivoice\install_omnivoice_windows.bat
scripts\tests\test_omnivoice_design.bat
run_radio.bat
```

In **Голос** (Voice), select **OmniVoice**, choose **Создать голос по описанию** (Design a voice from a description) and save. To clone a voice, provide a recording you have permission to use and an exact transcript. Whisper and GigaAM can transcribe the recording for you.

OmniVoice reuses a complete local model when available. Otherwise it downloads a pinned revision. See [model setup and manual updates](docs/OMNIVOICE_CORE_RU.md) for details. Other speech options include **Piper** with a separately installed voice and experimental **LM Studio TTS** with a compatible `/v1/audio/speech` endpoint.

## Settings and privacy

The first run creates `config.json`. See [the example configuration](config.example.json) for defaults. To try a different setup, stop the server and launch a separate configuration with its own profiles, speech cache and show plans.

```bat
run_radio.bat --config ".tmp\demo.json" --cache-dir ".tmp\demo-cache"
```

Music, voice recordings and model caches are still shared by default. Keep personal settings, recordings and credentials out of public archives.

The panel listens on `127.0.0.1` by default and has no built-in authentication. Keep it off the public internet. Model downloads, news, weather and track research can contact external services. The configured language model receives show context, which can include track titles, greetings and recent dialogue.

## Documentation

The detailed guides are in Russian.

- [Installation and troubleshooting](README_RU.md) · [Control panel and show planning](PROJECT_GUIDE_RU.md)
- [LM Studio settings](docs/LM_STUDIO_SETTINGS_RU.md) · [OmniVoice setup](docs/OMNIVOICE_CORE_RU.md) · [Reusing an existing installation](docs/OMNIVOICE_REUSE_ENV_RU.md)
- [News](docs/NEWS_AGENT_RU.md) · [Track profiles](docs/TRACK_PROFILES_RU.md) · [Games and guest segments](docs/ENTERTAINMENT_AGENT_RU.md)
- [Architecture](docs/ARCHITECTURE_RU.md) · [Known limitations](docs/PROJECT_GAPS_RU.md)

## Development and tests

After `setup_windows.bat`, run the checks from the project folder.

```bat
.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.venv\Scripts\python.exe -m ruff check .
.venv\Scripts\python.exe -m pyright
.venv\Scripts\python.exe -m pytest --cov -q
.venv\Scripts\python.exe -m bandit -c pyproject.toml -r ai_truck_radio_app tools ai_truck_radio.py
```

To hear the voice selected in `config.json`, run `scripts\tests\test_tts_windows.bat`. After a successful test, play `cache\test_tts_output.mp3`.

## License

The code is available under the [MIT License](LICENSE). Music, voice recordings and model weights are supplied separately and retain their own licenses.
