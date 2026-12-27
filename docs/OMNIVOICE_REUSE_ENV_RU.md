# Повторное подключение OmniVoice

Если радио и другая программа используют один Python и один каталог весов, переустановка или удаление общей папки может затронуть обе программы. Остановите радио перед изменением настроек. Для подключения готовой установки скачивать пакеты заново не требуется.

## Окружение находится в папке радио

1. Если отсутствует `.venv\Scripts\python.exe`, запустите `setup_windows.bat`. Это основное окружение радио.
2. Выполните `scripts\omnivoice\verify_omnivoice_windows.bat` для проверки `.venv_omnivoice`.
3. Чтобы вернуть стандартные пути в основном `config.json`, выполните `use_existing_omnivoice_env.bat`. Если текущие пути уже верны и нужно только включить синтезатор, достаточно `scripts\omnivoice\set_omnivoice_mode.bat`.
4. Проверьте выбранный голос через `scripts\tests\test_tts_windows.bat`. При успехе откройте `cache\test_tts_output.mp3` и запустите `run_radio.bat`.

Оба скрипта переключения вызывают `tools\set_voice_mode.py`. Они проверяют наличие выбранного Python и устанавливают `tts_backend` в `omnivoice`. Вариант `--reuse` дополнительно возвращает пять путей к значениям из таблицы.

| Поле в `config.json` | Стандартное значение |
|---|---|
| `omnivoice_python` | `.venv_omnivoice\Scripts\python.exe` |
| `omnivoice_hf_home` | `.hf_cache` |
| `omnivoice_hf_hub_cache` | `.hf_cache/hub` |
| `omnivoice_hf_xet_cache` | `.hf_cache/xet` |
| `omnivoice_torch_home` | `.torch_cache` |

Выбранная модель, устройство, состав ведущих, режим голоса и настройки LM Studio сохраняются. Эти скрипты не запускают переустановку OmniVoice и не обновляют веса.

## Окружение и модели находятся вне проекта

Укажите расположение интерпретатора и кэшей в своей конфигурации. В примере папка `shared-voice` и папка проекта лежат рядом. Относительные пути отсчитываются от корня проекта. Замените их на свои.

```json
{
  "tts_backend": "omnivoice",
  "omnivoice_python": "../shared-voice/.venv/Scripts/python.exe",
  "omnivoice_hf_home": "../shared-voice/hf",
  "omnivoice_hf_hub_cache": "../shared-voice/hf/hub",
  "omnivoice_hf_xet_cache": "../shared-voice/hf/xet",
  "omnivoice_torch_home": "../shared-voice/torch",
  "omnivoice_model": "k2-fsa/OmniVoice"
}
```

После ручной настройки не запускайте `use_existing_omnivoice_env.bat`, иначе эти пять путей снова станут локальными. Для проверки внешнего окружения используйте именно его Python. Готовые скрипты `verify_omnivoice_windows.bat` и `preload_omnivoice_model.bat` рассчитаны на локальные каталоги радио.

```bat
"..\shared-voice\.venv\Scripts\python.exe" tools\omnivoice_probe.py
.venv\Scripts\python.exe tools\test_tts_backend.py --config "config.json" --backend omnivoice
```

Если основную станцию менять не нужно, сначала создайте [отдельную конфигурацию и кэш эфира](../README_RU.md), внесите изменения туда и передайте её путь через `--config` в тесте. Параметр `--cache-dir` относится к файлам эфира. Расположение моделей задают поля из таблицы.

## Как сохранить совместимость с другой программой

Радио использует полный локальный снимок модели, на который указывает `refs/main`. При его отсутствии оно запрашивает ревизию `c5fdb5ccb189668d56333f77ba2629f4cd7535f4` и сохраняет существующий указатель без изменений. Если другой программе нужен конкретный снимок, оставьте его на диске. Для независимого выбора модели в радио задайте `omnivoice_model` полным путём к отдельному каталогу со всеми файлами модели.

Обновление весов выполняется [вручную](OMNIVOICE_CORE_RU.md). Обновление пакетов в общем окружении Python тоже повлияет на все программы, которые его используют. Очистка кэша речи в панели не удаляет модели или окружения.
