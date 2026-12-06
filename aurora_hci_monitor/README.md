# DOM Aurora HCI Monitor 0.2.0

Временная пассивная диагностика выбранного ТВ. Укажите тот же проверенный Bluetooth-адрес и адаптер, что в Bluetooth Remote. Установите `duration_seconds` от 30 до 300 секунд, запустите монитор до подключения ТВ и дождитесь итогового журнала. Включённая защита, `host_network` и `NET_RAW` позволяют открыть мониторный сокет Linux. Приложение читает события и автоматически завершается.

Метки `time` в UTC и `elapsed_ms` относятся к чтению события. `capture` обозначает запуск, `link` — отдельное соединение внутри запуска, `seq` — порядок. Идентификатор HCI handle может использоваться повторно. Запись начинается с видимого монитору Connection Complete для выбранного адреса. Уже открытые соединения и несовпавший private address могут остаться вне выборки.

Журнал содержит только структурированные метаданные. Для SMP это направление, opcode, причина отказа и IO capability / AuthReq для Pairing Request/Response. Для HCI видны transport, status, disconnect reason, состояние шифрования и отметки о запросе LTK и типе ответа. Для ATT выводятся только opcode и код ошибки. Содержимое пакетов, ключи, адреса устройств и числовое подтверждение в журнал не попадают.

До 160 записей ATT и до 240 прочих событий хранятся в памяти раздельно. В конце сеанса записи выводятся по порядку с числом вытесненных событий. Пропуск в выдаче ограниченного монитора оставляет событие непроверенным. [Сценарий аппаратной приёмки](../aurora_bt_remote/README.md#один-проход-аппаратной-приёмки)

## Classic HID feasibility (0.3.0, experimental)

Default mode remains passive. Explicitly select `mode: classic_preflight` and the saved TV address, then start this existing diagnostic app once. The additional host D-Bus permission is used to read the selected adapter and paired Classic bearer, and temporarily register the standard HID UUID with authentication and authorization required. It does not change daemon configuration, trust, pairing, adapter state, or accept incoming connections. Local PSM bind probes immediately close without listening. Only after confirmed SDP registration and a rechecked saved Classic bond with no active connection, the probe may open the two outgoing L2CAP channels (8 seconds each), then closes them without sending HID reports. If registration is refused, no outgoing connection is attempted. The profile is unregistered and its bus disconnected on exit. Never disable protection or use a custom UUID to evade a conflict. Successful sockets alone do not prove keyboard readiness. Restore mode to passive after the experiment. No production transport or remote UI is changed.

This targets the actual platform limitation reported in BlueZ issue #1168 and the UUID duplication check in ProfileManager1.RegisterProfile. Hardware verification remains necessary.
