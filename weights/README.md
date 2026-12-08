# Локальные веса YOLO

Если веса уже есть, положите их в эту папку с именами из таблицы.
При загрузке с Hugging Face скачайте `best.pt` для каждой задачи и
переименуйте файл.

| Файл в `weights/` | Источник |
| --- | --- |
| `layout.pt` | [layout/best.pt](https://huggingface.co/p4ulbr4dl3y/eskd-yolo26/blob/main/layout/best.pt) |
| `text.pt` | [text/best.pt](https://huggingface.co/p4ulbr4dl3y/eskd-yolo26/blob/main/text/best.pt) |
| `arrows.pt` | [arrows/best.pt](https://huggingface.co/p4ulbr4dl3y/eskd-yolo26/blob/main/arrows/best.pt) |
| `symbols.pt` | [symbols/best.pt](https://huggingface.co/p4ulbr4dl3y/eskd-yolo26/blob/main/symbols/best.pt) |

Дополнительный `yolo26n-text.pt` подключается флагом `--scene-weights`
у сервера или `--scan-text` у CLI. Команды запуска есть в
[AGENTS.md](../AGENTS.md).

Папка по умолчанию используется и в API, и в CLI. Флаг `--weights` позволяет
указать другую папку. Все файлы модели игнорируются Git.
