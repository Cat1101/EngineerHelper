# Пять навыков GigaCowork для EngineerHelper

Инженер подключает личный аккаунт Keycloak и задаёт вопрос в чате. Агент получает через MCP фрагменты сохранённой работы, совпадения из локального PDF и строки ведомости. Утверждение работы и подтверждение изменений справочника выполняются в EngineerHelper. Qwen и отдельный ключ GigaChat API для этих сценариев не нужны.

## Локальный запуск в Windows PowerShell

В корне проекта установите зависимости и проверьте Poppler.

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[mcp,dev]"
Get-Command pdftoppm
```

При первом импорте realm Keycloak создаёт клиент `gigacowork` вместе с веб-клиентом. До первого запуска задайте в локальном `.env` отдельный случайный `MCP_CLIENT_SECRET`. Для локальной проверки оставьте `MCP_RESOURCE_URL=http://127.0.0.1:8766/mcp`. Для внешнего подключения укажите адрес, совпадающий с `--resource`. Настройте роли по [основной инструкции](../README.md).

```powershell
docker compose up -d
```

Для существующего realm повторный запуск Compose не обновляет клиентов и аудиторию. Если клиента `gigacowork` ещё нет, добавьте его через **Clients → Import client** из [client.example.json](../integrations/gigacowork/client.example.json). Если клиент уже есть, сверьте его параметры с примером. Оставьте клиент веб-приложения без изменений. В разделе Credentials получите секрет клиента коннектора для ввода при проверке. Храните его вне репозитория.

Для локальной проверки в примере заданы Standard Flow, PKCE S256, callback `http://127.0.0.1:8767/callback`, роли `engineer_helper_roles` и аудитория `http://127.0.0.1:8766/mcp` в access token.

Из локального комплекта скопируйте только каталог `.local/plant-case` в одноимённый каталог проекта. В двух окнах PowerShell из корня задайте одинаковые пути. PDF для поиска должен иметь то же имя, что в machines.json.

```powershell
$case = ".local/plant-case"
$sources = @("--plant-pdf", "$case/source/Оборудование предприятия.pdf", "--machine-catalog", "$case/machines.json", "--tool-inventory", "$case/inventory.xlsx", "--work-dir", ".local/works")
```

В первом окне запустите веб-приложение, во втором — коннектор.

```powershell
.\.venv\Scripts\python.exe -m engineer_helper.server --port 8765 --device cpu @sources
# Во втором окне после задания $case и $sources
.\.venv\Scripts\engineer-helper-mcp.exe @sources
```

В третьем окне выполните команду ниже. Введите секрет клиента в скрытом приглашении и войдите в открывшемся браузере. Клиент покажет имена инструментов и цитаты из PDF для 2Н135 с номерами страниц.

```powershell
.\.venv\Scripts\python.exe scripts/check_mcp.py
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

## Подключение на стенде

1. Администратор согласует передачу возвращаемых фрагментов, маршрут и TLS. MCP слушает loopback. HTTPS reverse proxy должен направлять `/mcp` и `/.well-known/oauth-protected-resource/mcp` на порт 8766 с исходным Host и Authorization. Пример конфигурации для Caddy — [Caddyfile.example](../integrations/gigacowork/Caddyfile.example). Укажите внешние URL через `--resource https://<mcp-host>/mcp --issuer https://<keycloak-host>/realms/engineer-helper --app-origin https://<web-host>`. Веб-приложение и коннектор должны использовать одинаковый issuer и хранилище работ. Настройте внешний адрес веб-приложения по README. В настройках Audience mapper клиента `gigacowork` задайте Included Custom Audience, совпадающий с `--resource`.
2. В администрировании GigaCowork добавьте коннектор **EngineerHelper**. Для описания используйте «Работы технолога, выноски чертежей, подбор станков и инструмента, предложения операций и изменения оборудования». Укажите внешний HTTPS URL с путём `/mcp`. Подтвердите у администратора поддержку Streamable HTTP, доступность issuer и точный callback этого стенда. Зарегистрируйте его в Keycloak.
3. Выберите индивидуальный OAuth 2.0 Authorization Code, PKCE S256, client ID `gigacowork`, его секрет и scope `openid`. Для адресов авторизации, токена и отзыва добавьте к issuer соответственно `/protocol/openid-connect/auth`, `/protocol/openid-connect/token`, `/protocol/openid-connect/revoke`. Администратор подключает коннектор, каждый инженер отдельно входит через раздел коннекторов. Общая авторизация администратора даёт всем один аккаунт и несовместима с разграничением работ.
4. В **Каталоги → Навыки → Создать навык → Загрузить файл навыка** импортируйте пять файлов из [integrations/gigacowork](../integrations/gigacowork), каждый отдельным навыком. Добавьте их в пространство команды. При ручном вводе перенесите поля name, description, topic и тело Markdown. В новом чате выберите EngineerHelper и проверьте сценарий каждым аккаунтом. [Навыки](https://cowork.ru/docs/GigaCowork/26.11.3/skills.html) · [Коннекторы](https://cowork.ru/ai-platform/docs/GigaCowork/26.8.4/admin_connectors.html)

## Демонстрация за четыре минуты

До выступления старший создаёт общую работу «Корпус 2» с файлом `drawings/Корпус 2 чертеж.pdf`, страница 1, и назначает инженера. Входные документы сохраняйте только локально. Заводской каталог комплекта описывает группу 2Н135 на участке. Для показа ремонта конкретного станка используйте **учебный экземпляр** в отдельной копии каталога. Выполните в PowerShell один раз и замените путь machines.json в обоих процессах на machines-demo.json.

```powershell
$catalog = @(Get-Content "$case/machines.json" -Raw -Encoding utf8 | ConvertFrom-Json)
$demo = $catalog | Where-Object model -eq '2Н135' | Select-Object -First 1 | Select-Object *
$demo | Add-Member inventory_number 'DEMO-2N135-01'
$demo.evidence = 'Учебный экземпляр для защиты. В заводском PDF подтверждена только группа.'
ConvertTo-Json -InputObject @($catalog + $demo) -Depth 10 | Set-Content "$case/machines-demo.json" -Encoding utf8
```

- **0:00–1:15.** Инженер спрашивает «По Корпусу 2 подбери станок и метчик для 2 отв. M8-6Н». Открывает страницу PDF и строку Excel, уточняет глубину. Номер склада, остаток и дату берёт из ответа.
- **1:15–2:15.** «Проверь готовность и подготовь черновик операции. Зафиксируй выбранный учебный станок DEMO-2N135-01 и сохрани предложение». Открывает версию в карточке.
- **2:15–3:15.** Старший в своём аккаунте просит оформить ремонт DEMO-2N135-01, указывает срок и основание «Учебная заявка ДЕМО-1». Открывает ссылку из чата. Если нужен вход через Keycloak, после входа в той же вкладке откроется заявка. Старший сверяет станок, старое и новое значения и нажимает «Подтвердить показанное изменение».
- **3:15–4:00.** «Какие работы затронул ремонт этого станка?» Агент показывает зафиксированную операцию и исполнителя. Повторный подбор показывает ремонт. Старший решает, нужно ли возвращать карточку инженеру.
