# Проверка Yandex Smart Home Manager 0.1.0

## Результаты

Проверка выполнена на Home Assistant Core **2026.11.3**, Home Assistant Frontend
**20261028.8** и Python **3.14.10**. Экземпляр HA использовал временный каталог
и слушал loopback. Устройства, сценарии, учётные записи, авторизация и облачные
ответы в тестах синтетические.

| Проверка | Результат |
| --- | --- |
| Новые тесты менеджера | **32 прошли** |
| Регрессии существующего Python-набора репозитория | **66 прошли** |
| Регрессии панели Bluetooth Remote | **6 прошли** |
| Ruff, форматирование Python, синтаксис JavaScript, Git diff | Пройдены |
| Установка в отдельный Core | Config flow из локальной копии, регистрация панели, перезагрузка записей, удаление менеджера и его кеша |
| Контракт API Home Assistant | Семь сервисов обнаружены в `GET /api/services`, получен `service_response`, проверены администратор, обычный пользователь и анонимный запрос |
| Запросы к Яндексу | Mock подтвердил единственный GET-путь инвентаризации, отключённые перенаправления, пагинацию, обработку 401/403/429/5xx и таймаута. Отдельно проверены OAuth callback и разрешение `iot:view` |
| Снимки и аудит | Проверены сохранение последней успешной выборки, повторная загрузка, единственный запрос при конкурирующих обновлениях, изоляция аккаунтов и каналов, доказательства находок |
| Панель в Chromium | Реальная панель HA на 1440×900 и 390×844, поиск, дерево, карточка, сценарии, находки, локальные скачивания JSON/CSV и безопасное представление формул CSV |

Предупреждения цикла тестов относятся к Home Assistant Core и его зависимостям
на Python 3.14. Проверки панели с синтетическими данными завершились без
необработанных ошибок в браузере.

## Границы проверки

На установленном HA выполнено диагностическое чтение версии, состояния
Yandex Station и структуры `data.device`. Установка менеджера, перезапуск HA
и чтение живых облачных данных не выполнялись. Quasar-пути подтверждены
по исходникам тега Yandex Station, без запросов к живой сессии.

Подключённый HA MCP вернул пустой каталог для домена ещё не установленного
менеджера. Способ обнаружения сверили с каталогом сервисов реального Core
на изолированном экземпляре, где штатный REST-вызов вернул response data.
Сквозной вызов через подключённый MCP возможен после согласованной установки.
Документированный GET API доступен при сохранении режима Read Only у MCP.

## Воспроизведение

В отдельном Python 3.14 virtualenv из корня репозитория

```bash
python -m pip install -r tests/yandex_smart_home_manager/requirements.txt
python -m playwright install chromium
ruff check custom_components/yandex_smart_home_manager tests/yandex_smart_home_manager
ruff format --check custom_components/yandex_smart_home_manager tests/yandex_smart_home_manager
node --check custom_components/yandex_smart_home_manager/frontend/panel.js
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest -p pytest_asyncio.plugin -q tests/yandex_smart_home_manager
```

Переменная `YSHM_SCREENSHOTS` указывает каталог для необязательных снимков
интерфейса с тестовыми данными. Для GitHub Actions добавлен отдельный workflow
менеджера. План согласованной установки и обратного удаления описан в README.

[Установка и откат](../custom_components/yandex_smart_home_manager/README.md) ·
[Исследование источников](YANDEX_SMART_HOME_MANAGER_RESEARCH.md)
