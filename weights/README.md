# Локальные веса YOLO

Положите сюда `layout.pt`, `text.pt`, `arrows.pt` и `symbols.pt` из вашей
копии [ESKD-YOLO26](https://huggingface.co/p4ulbr4dl3y/eskd-yolo26).
Дополнительный детектор текста подключается флагом `--scene-weights` у
сервера или `--scan-text` у CLI.

Папка по умолчанию используется и в API, и в CLI. Флаг `--weights` позволяет
указать другую папку. Все файлы модели игнорируются Git.
