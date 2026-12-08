# EngineerHelper

Запускайте команды из корня `EngineerHelper`. Веб-прототип использует
YOLO26 для поиска областей и Qwen 8B через OpenAI-совместимый API для
чтения чертежа. После анализа в браузере можно исправить карточку вручную.

## Локальные файлы

- Положите свой `.env` рядом с `pyproject.toml`. Шаблон настроек лежит
  в [.env.example](.env.example). Для Polza укажите
  `QWEN_BASE_URL=https://polza.ai/api/v1`,
  `QWEN_MODEL=qwen/qwen3-vl-8b-instruct` и свой `QWEN_API_KEY`.
- Положите `layout.pt`, `text.pt`, `arrows.pt` и `symbols.pt` в `weights/`.
  Ссылки на веса и имена файлов есть в [weights/README.md](weights/README.md).
- Если есть дополнительный детектор `yolo26n-text.pt`, положите его туда же.
  Он подключается флагом `--scene-weights weights/yolo26n-text.pt`.
  PP-OCR относится к отдельному CLI-режиму для архивных сканов.

## Запуск в Windows PowerShell

Используйте Python 3.10 или новее. Если `.venv` уже создано и зависимости
установлены, достаточно последней команды.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\python.exe -m engineer_helper.server --port 8765 --device cpu
```

На Linux и macOS вместо `.\.venv\Scripts\python.exe` используйте
`./.venv/bin/python`. Для NVIDIA с установленной сборкой PyTorch с CUDA
замените `--device cpu` на `--device 0`.

Сервер автоматически читает `.env` и `weights/` из корня проекта.
Для других путей используйте `--env-file` и `--weights`.

Откройте [EngineerHelper](http://127.0.0.1:8765/). Нажмите
**Открыть чертёж** и выберите PNG или JPEG до 16 МБ. Лист сразу появится,
а рядом будет статус анализа. После ответа Qwen в карточке можно
исправлять записи, добавлять пропущенные и оставить комментарий инженера.
Последний черновик сохраняется в этом браузере.

Если анализ на стартовом экране недоступен, проверьте `available`,
`model` и `missing_weights` в [статусе сервера](http://127.0.0.1:8765/api/status).
Поле `available` проверяет наличие ключа и файлов. Ключ проверяется
провайдером при первом запросе анализа.

## Работа с репозиторием

- Пишите Python по PEP 8. Используйте четыре пробела для отступов,
  одну команду на строку, понятные имена и небольшие функции.
- Перед коммитом проверьте `git status --short`. `.env`, файлы моделей
  и локальные результаты исключены из Git через `.gitignore`.
- Команды проверок приведены в [README.md](README.md#проверки-при-разработке).
