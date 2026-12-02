# Codex — этап 2: стабилизация Bluetooth-пульта YaOS

## Цель и исходная точка
Репозиторий Fehuv/dom-aurora-apps, main. Предыдущий PR #1 принят; изменения 0.3.1–0.3.4 находятся в main. Не начинай с нуля. Текущая установленная версия aurora_bt_remote — 0.3.4 (blob hid.py 4efb676d1e7e15de478eb08d362677cd93abd9ef на момент диагностики). Цель — стабильный локальный BLE HID-пульт Яндекс ТВ Станция Mini LED 55 на YaOS, управление через Home Assistant и в конечном счёте DOM Aurora. Google-сервисы, ADB, root на ТВ не требуются. Bluetooth LE и работоспособность HID на этом реальном ТВ уже подтверждены. Не переключай транспорт на Classic без новых доказательств.

## Инфраструктура
Raspberry Pi 5 ARM64, HA OS 18.5, Core 2026.11.3, Supervisor 2026.11.0, Linux 6.18.59-haos-raspi, Broadcom bcm43438-bt hci0. Add-on abf2067d_aurora_bt_remote, защищённый Ingress, host_dbus, обычная контейнерная сеть. Настроенный адрес целевого ТВ находится в локальных options.json; не публикуй его. auto_reconnect=false. Также установлен отдельный abf2067d_aurora_hci_monitor 0.1.0 — пассивный Linux HCI monitor socket с host_network и NET_RAW, защита включена, работает до 300 с, не сохраняет ключи/сырые пакеты, не отправляет команды контроллеру. Предыдущий btmon в основном контейнере завершался EAFNOSUPPORT. Прочитай docs/BLUETOOTH_RESEARCH.md и историю Git. Backup 0.2.4 существует, но откатить к ней без оснований не нужно. Подготовь обратимый откат именно к 0.3.4.

## Наблюдения (сокращённый журнал реального устройства, 2026-12-02)
Первоначальные попытки: повторяющиеся Connected True/False; исходящее Device1.Pair иногда завершалось, но часто AuthenticationFailed или тайм-аут. Старая пара однажды удалялась в 0.2.4. 0.3.1 добавил ограниченный StartDiscovery/StopDiscovery через отдельный D-Bus sender. 0.3.2 регистрирует адресный Agent1 до входящего окна рекламы и проверяет Pairable.

Критический успешный сценарий на 0.3.2 (порядок строк сохранён):
    Scoped incoming agent registered before advertising
    Incoming preflight Pairable=True
    Pairing window opened (incoming)
    Selected TV Connected=True
    Selected TV ServicesResolved=True
    Selected TV authorized by scoped agent
    Selected TV Paired=True
    Selected TV Bonded=True
    GATT read pnp
    Scoped incoming agent removed
    Pairing window closed
    Connectable, non-discoverable advertising enabled
    GATT read information
    GATT read map
    GATT read Report Reference (3 раза)
    GATT subscribed keyboard
    GATT subscribed consumer
    GATT subscribed boot
    GATT write leds
    Selected TV ServicesResolved=False
    HID press/release written: down
    HID press/release written: up
    HID press/release written: up
    HID press/release written: down
    HID press/release written: down
    HID press/release written: up
    Selected TV Connected=False
    GATT HID registered
    Aurora GATT refreshed after selected TV disconnect
    Connectable, non-discoverable advertising enabled
Пользователь подтвердил фактическое управление стрелками на ТВ, после чего связь оборвалась. Работоспособность остальных клавиш и перезагрузки не проверена. ServicesResolved относится к удалённым сервисам, не к готовности локального HID.

0.3.3 сохраняет GATT при обычном переподключении, оставляет ручное обновление GATT, добавляет видимую рекламу на 120 с для существующего bond. Результат: циклы Connected=True/False, HID-подписки не восстановились.
HCI в этот момент: LE connection complete (status=0), TX SMP Security Request 0x0B, RX Pairing Request 0x01, TX Pairing Failed 0x05 reason=0x05, disconnect reason=0x16. Pairing Not Supported — отказ со стороны Pi. Это наблюдение, не доказательство конкретной причины в BlueZ.

0.3.4: восстановление существующей пары теперь регистрирует ограниченного агента до рекламы, удерживает его 120 с, не удаляет bond, не перезапускает рекламу на активном соединении. При сборке ARM64 22 lifecycle-теста прошли. Свежий журнал:
    Aurora 0.3.4 started
    GATT HID registered
    Scoped incoming agent registered before advertising
    Incoming preflight Pairable=True
    Bonded recovery window opened for 120 seconds with scoped agent; no bond deletion
    Selected TV Connected=True
    Selected TV Connected=False
    Selected TV Connected=True
    Selected TV Connected=False
    Selected TV Connected=True
    Selected TV Connected=False
    BlueZ released advertisement
    Scoped incoming agent removed
    Bonded recovery window ended
    Connectable, non-discoverable advertising enabled

Свежий HCI (0.3.4, по порядку событий одного LE handle 64, только метаданные):
    LE connection complete status=0
    RX SMP Pairing Request 0x01
    TX SMP Pairing Response 0x02
    RX SMP Pairing Public Key 0x0C
    TX SMP Pairing Public Key 0x0C
    TX SMP Pairing Confirm 0x03
    RX SMP Pairing Random 0x04
    TX SMP Pairing Random 0x04
    TX SMP Pairing Failed opcode=0x05 reason=0x0C
    RX SMP Pairing DHKey Check 0x0D
    LE disconnect reason=0x22
В другой попытке наблюдалась та же последовательность с disconnect reason=0x16, а на handle 65 — reason=0x3E. В свежей выборке нет подтверждённого успешного шифрования или новых HID-подписок после разрыва. Монитор ограничен 400 событиями; не утверждай, что ненаблюдавшееся событие точно отсутствовало. Не путай SMP opcode 0x0C (Public Key) и reason 0x0C (Numeric Comparison Failed). Спецификация: https://www.bluetooth.com/wp-content/uploads/Files/Specification/HTML/Core-62/out/en/host/security-manager-specification.html

## Главная гипотеза для проверки
В hid.py Agent.RequestConfirmation(device, passkey) после verify() безусловно выбрасывает org.bluez.Error.Rejected с текстом Use system agent for numeric comparison. Агент регистрируется с NoInputNoOutput; RequestDefaultAgent не вызывается. Ошибка SMP reason=0x0C теперь указывает на этап LE Secure Connections / Numeric Comparison. Нужно установить, какой именно агент получил запрос и почему он отвергнут. Сам журнал не подтверждает вызов RequestConfirmation. Не лечи это безусловным return/автоматическим принятием числового подтверждения. Разработай безопасную явную процедуру подтверждения человеком (если данный метод действительно требуется), с проверкой целевого peer, ограниченным окном, состоянием pending confirmation, отменой, тайм-аутом, логами без секретов. При необходимости реализуй DisplayYesNo и асинхронные D-Bus callbacks, проверь отсутствие deadlock с Controller.lock и HTTP refresh. Не меняй системный агент глобально и не отключай требования шифрования/аутентификации. Проверь, как BlueZ и AOSP выбирают IO capability/association model, bond и транспорт, когда ТВ инициирует повторное сопряжение. Объясни, как отличить устаревший bond, отвергнутое подтверждение, отсутствие LTK, конфликт BR/EDR и ошибки CCCD.

## Что требуется выполнить
1. Полноценное ревью текущего main (hid.py, hogp.py, web.py, panel.js, panel.html, diagnostics.py, custom_components, тесты, HCI monitor). Сохрани рабочий путь передачи HID через адресный FD, проверку LE/CCCD и адреса, шифрование. Проанализируй успешную последовательность 0.3.2 и разрыв.
2. Устранить подтверждённые недостатки сопряжения/восстановления. Отдельно рассмотреть преждевременное удаление Agent1 после Bonded=True до завершения GATT, отключение/смену рекламы и управление её Release, пересечение lifecycle и UI, ложный Connected при BR/EDR, кэш GATT/CCCD. Не объявлять любую из этих гипотез доказанной.
3. Сделать однозначную машину состояний и один понятный мастер подключения/восстановления: поиск, запрос ТВ, подтверждение, bonded, encrypted, HID subscribed, готовность кнопок, потеря связи, восстановление. Различать новый bond и восстановление. Не скрывать нужную кнопку в свёрнутом блоке. Не удалять существующие пары автоматически.
4. Расширить диагностику: журнал вызовов Agent1 без passkey/ключей (в UI краткоживущее число допускается только для подтверждения), причина отклонения, версия BlueZ при доступности; HCI monitor — временные метки и идентификаторы сеансов, безопасные поля IO capability/AuthReq/SC/MITM/bonding из Pairing Request/Response, статусы encryption/auth/disconnect, приоритет ошибок SMP/HCI даже после лимита многочисленных ATT. Не сохранять сырые пакеты, LTK, IRK, DHKey, public key payload, random, числовой код или данные других устройств. Не включать дополнительную рекламу или мониторинг постоянно.
5. Проверить существующие тесты, добавить сценарии Numeric Comparison подтверждение/отказ/тайм-аут/чужой peer, завершение окна во время запроса, исчезновение/перезапуск BlueZ, повторное подключение с bond, сохранённая CCCD, отказ 0x05/0x0C, освобождение агента и одновременные запросы UI. ARM64 сборка должна запускать тесты; не заявлять сборку на физическом Pi без подтверждения. По возможности испытать изолированную D-Bus интеграцию. HCI parser тестировать синтетическими пакетами.
6. После успешного аппаратного сопряжения проверить все кнопки, затем восстановление после отключения ТВ, перезапуска приложения, перезагрузки ТВ/HA и интеграцию remote.aurora_kitchen_tv. Не включать auto_reconnect/автозапуск до аппаратной приёмки. Подготовить краткий порядок тестирования, который выполняется за один проход, а не очередную серию ручных экспериментов.
7. Подготовить новую версию (например 0.4.0), отчёт с доказательствами, инструкцию установки и отката; изменения в отдельной ветке feature/yaos-remote-stabilization, PR в main без автоматического merge. Отдельно укажи, какие проверки не удалось провести и какой конкретно аппаратный тест нужен. Если есть доступ к HA через уже подключённый API, можно читать журналы и состояние, но не менять рабочий экземпляр в ходе задания.

## Ограничения
Не менять роутер, VPN, DNS, Zigbee, Matter, PiPup, другие ТВ и интеграции. Не отключать защиту HA, не заменять системный агент без отдельного обоснованного плана и согласования, не сбрасывать Bluetooth, не удалять посторонние пары, не ослаблять аутентификацию. Не хранить персональные адреса, токены, ключи или необработанные логи в публичном GitHub. Предпочитать воспроизводимые исправления и измеримые результаты; не повторять испытания без новой гипотезы. Ответ и документация на русском.

## Критерии приёмки
Устойчивое BLE-соединение, сохранённый bond с обеих сторон, подтверждённое шифрование, подписки HID, реальная реакция всех заявленных клавиш, отсутствие цикла подключения/разрыва, восстановление после штатного отключения и перезапуска, отсутствие влияния на чужие устройства. Готовность к интеграции с дворцовым пультом. Пока доказано только кратковременное управление стрелками в 0.3.2; остальное не считать выполненным.
