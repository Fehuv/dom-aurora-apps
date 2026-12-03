# DOM Aurora. Исправления после аппаратной проверки

Карточка `aurora-palace-universal-tv-v19` используется напрямую на панели Grafinia и через `aurora-palace-tv-tile-v1` на основной панели ТВ. Для проверки использованы фактические модули этих карточек и их зависимости из HA. Снимки ресурсов содержат настройки дома и хранятся локально. В репозитории находятся код точечного обновления и скриншоты с тестовыми данными. [Issue #7](https://github.com/Fehuv/dom-aurora-apps/issues/7)

## Исправления

| Сценарий | Результат |
| --- | --- |
| Стрелки | У стрелок был виден прямоугольный нативный tap highlight. Кроме того, абсолютный элемент `.tv4flash` мог позиционироваться относительно заголовка модали. Подсветка стрелок теперь круглая и ограничена кнопкой. Клавиатурный `:focus-visible` сохранён. |
| Меню | Подпись «Меню (HID)». После отправки карточка предлагает проверить реакцию на ТВ. |
| Экран | При известном отсутствии разрешения карточка объясняет его рядом с пультом. При запоздалой ошибке PiPup она выводит такое же краткое объяснение. Пробуждение доступно независимо от разрешения на выключение экрана. |
| Bluetooth | Администратор попадает в штатную панель приложения через `/app/<slug>`. Если Ingress недоступен, карточка показывает ошибку и сохраняет открытый пульт. После смены пользователя устаревший результат игнорируется. |
| Просмотр | Кадры и обложки помещаются в модаль. Отдельный плеер YouTube получает позицию ТВ через `start`. На узких экранах он масштабируется целиком, сохраняя 16:9 и внутреннюю высоту от 200 CSS px. |
| Приложения | Кнопка «Пульт» в закреплённом заголовке возвращает в текущую комнату. Внизу прокрутки учтён системный отступ. Кнопка питания в просмотре использует `mdi:power`. |

## Меню и переход в Bluetooth

В Bluetooth Remote 0.4.0 клавиша `menu` использует Consumer Page `0x0C`, Usage `0x0040` и Report ID 2. Транспорт выдаёт `40 00` при нажатии и `00 00` при отпускании. В Boot Protocol эта клавиша отсутствует. Android сопоставляет usage с Linux `KEY_MENU` (139), а `Generic.kl` связывает его с Android `KEYCODE_MENU` (82). Текущее приложение может обработать его как вызов контекстного меню. Документация YaOS описывает открытие системных настроек через экранную шестерёнку, но не описывает поведение HID Menu. Подтверждение Bluetooth Remote относится к отправке отчёта. Действие на YaOS остаётся для аппаратной проверки. [Код Bluetooth Remote](../aurora_bt_remote/hogp.py) · [USB HID](https://usb.org/sites/default/files/hut1_3_0.pdf#page=124) · [Android HID](https://source.android.com/docs/core/interaction/input/keyboard-devices#hid-consumer-page-0x0c) · [AOSP Generic.kl](https://android.googlesource.com/platform/frameworks/base/+/refs/heads/main/data/keyboards/Generic.kl#160) · [Справка YaOS](https://alice.yandex.ru/support/ru/tv/settings/settings-menu)

В рабочем HA Core 2026.11.3 зарегистрирована общая панель `app`, приложение запущено с Ingress. Frontend 20261028.8 использует маршрут `/app/<slug>` и создаёт Ingress-сессию при входе в эту панель. Карточка предварительно запрашивает доступ через штатный WebSocket API. Адрес сессионного Ingress не используется для перехода. Обычная роль не видит кнопку, проверка авторизации остаётся у Supervisor. Диагностическое подключение получило `Unauthorized` на запрос Ingress, поэтому живой вход проверяется отдельно администратором. [Версия frontend в Core](https://github.com/home-assistant/core/blob/2026.11.3/homeassistant/components/frontend/manifest.json) · [Зарегистрированная панель](https://github.com/home-assistant/frontend/blob/20261028.8/src/panels/app/ha-panel-app.ts#L195-L238) · [Ingress WebSocket](https://github.com/home-assistant/frontend/blob/20261028.8/src/data/hassio/ingress.ts#L22-L35)

## Разрешение на выключение экрана PiPup

Диагностика PiPup показала интеграцию 2.0.0, APK 1.0.0 на Android SDK 34, `canSleep=false`, `canWake=true` и `sleep_method=null`, хотя выключатель в HA был `on`. Проверка владельца на SK68Y подтвердила, что **Fix** и запуск настроек специальных возможностей не дали PiPup нужного разрешения. Повторное чтение HA подтвердило `can_sleep=false` и `sleep_method=null`. Выключение экрана через PiPup на этой прошивке остаётся заблокированным. [Результат проверки владельца](https://github.com/Fehuv/dom-aurora-apps/issues/10) · [PiPup PowerController](https://github.com/mhoogenbosch/PiPup/blob/v1.0.0/app/src/main/java/nl/rogro82/pipup/PowerController.kt#L61-L68)

Яндекс документирует команду «Алиса, выключи экран» во время прослушивания музыки. На рабочем HA зарегистрирован сервис `yandex_station.send_command` с `sendText` для сущности ТВ Станции. Следующая аппаратная проверка — произнести команду на телевизоре во время музыки и убедиться, что экран погас, а звук продолжился. Если голосовая проверка пройдёт, отдельным тестом проверить ту же фразу через сервис HA. Результат голосовой команды и вызова HA на SK68Y пока не подтверждён. [Справка Яндекса](https://alice.yandex.ru/support/ru/tv/alice-control/yaosx) · [Документация YandexStation](https://github.com/AlexxIT/YandexStation#получение-ответов-от-колонки)

Ниже описаны штатные механизмы PiPup для прошивок, на которых система позволяет выдать разрешение.

1. На телевизоре откройте PiPup. В списке разрешений найдите **Screen on/off** и нажмите **Fix**.
2. В системном диалоге Android нажмите **Активировать**, если готовы выдать PiPup право администратора устройства для блокировки экрана. На этапе диалога можно нажать **Отмена**. Для отката откройте системные настройки → **Безопасность** или **Конфиденциальность** → **Приложения администратора устройства** → **PiPup** → **Деактивировать**. [Экран PiPup](https://github.com/mhoogenbosch/PiPup/blob/v1.0.0/app/src/main/java/nl/rogro82/pipup/MainActivity.kt#L192-L203) · [Политика `force-lock`](https://github.com/mhoogenbosch/PiPup/blob/v1.0.0/app/src/main/res/xml/device_admin.xml)
3. Альтернативный способ доступен в **Настройки → Специальные возможности → Службы → PiPup**. Выберите службу с точным названием **PiPup** и включите её. Для отката выключите её в том же меню. [Проверки разрешений в APK](https://github.com/mhoogenbosch/PiPup/blob/v1.0.0/app/src/main/java/nl/rogro82/pipup/Permissions.kt#L154-L165)
4. В диагностике снова проверьте `can_sleep=true`, `sleep_method=device_admin` или `accessibility` и `can_wake=true`. После этого отдельной аппаратной проверкой подтвердите, что «Экран» выключает экран и затем пробуждает его. [Диагностика APK](https://github.com/mhoogenbosch/PiPup/blob/v1.0.0/app/src/main/java/nl/rogro82/pipup/PiPupService.kt#L1406-L1442)

## Проверка

Установленные модули воспроизведены в Playwright с эмуляцией iPhone 13/WebKit и Pixel 7/Chromium. Проверены плитка ТВ и прямое использование v19, touch и клавиатура, отложенные ответы, обе роли, ошибки Screen и Bluetooth, смена учётной записи и комнаты, сохранение DOM и фокуса, отсутствие очереди HID и маршрут `volume_step_up`. Проверены 320, 375, 390, 430 CSS px и landscape с асимметричными отступами. Заглушка YouTube проверяет границы, внутренний размер iframe и `start=30`. Воспроизведение и элементы управления реального YouTube на телефоне остаются для проверки на устройстве. [Требования к размеру плеера YouTube](https://developers.google.com/youtube/player_parameters#Requirements)

| Профиль | Скриншоты |
| --- | --- |
| iPhone 13 / WebKit | [Пульт](images/aurora-issue7/webkit-remote.jpg) · [Приложения](images/aurora-issue7/webkit-apps.jpg) · [Просмотр](images/aurora-issue7/webkit-preview.jpg) |
| Pixel 7 / Chromium | [Пульт](images/aurora-issue7/chromium-remote.jpg) · [Приложения](images/aurora-issue7/chromium-apps.jpg) · [Просмотр](images/aurora-issue7/chromium-preview.jpg) |

Для воспроизведения теста нужны локальный снимок ресурсов, Playwright и установленный браузер. `AURORA_CARD_KIND=panel` проверяет прямую карточку v19. По умолчанию используется плитка. `AURORA_BROWSER_ENGINE=webkit` выбирает WebKit, по умолчанию используется Chromium.

```sh
AURORA_HARDWARE_UI=1 AURORA_LIVE_RESOURCES=/path/to/private/snapshot \
  node --test tests/test_palace_remote_browser.mjs
```

## Снимок и откат

Исходный SHA-256 модуля v19 `1914f94e2dca583876126694655b964e857738073d20259781e088659f12887c`. SHA-256 плитки `dddf69c45f79688665aff4bf4a88ace09f0e2fbca4b1b0c94edafb6d29ab92ba`. Обновление заменяет единственную строку регистрации в inline-ресурсе v19. После сохранения HA вернул `f19d5cb3655fe18daaba7b1c413e521f365b9791617ba2e3ec924fa70d7c6c16`. При повторном чтении модуль совпал с протестированным файлом побайтно. Конфигурации обеих панелей сохранили исходные контрольные суммы.

При откате поменяйте местами `old` и `new` из локального `patch.json` и примените обратную замену к тому же ресурсу, передав текущий SHA-256 как предусловие. Сверьте прочитанный после отката SHA-256 с исходным и обновите вкладку HA. Для восстановления также сохранён исходный JS. [Генератор](../lovelace/prepare-palace-hardware-update.mjs) · [Тест обратимости](../tests/test_palace_remote_update.mjs)
