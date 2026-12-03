const state = document.querySelector("#state");
const step = document.querySelector("#step");
const message = document.querySelector("#message");
const bondStatus = document.querySelector("#bond-status");
const passiveReconnect = document.querySelector("#passive-reconnect");
const pairingResult = document.querySelector("#pairing-result");
const recoveryStatus = document.querySelector("#bond-recovery-status");
const recoveryTiming = document.querySelector("#bond-recovery-timing");
const diagnostics = document.querySelector("#diagnostics");
const confirmation = document.querySelector("#confirmation");
const confirmationCode = document.querySelector("#confirmation-code");
const confirmationTime = document.querySelector("#confirmation-time");
const approve = document.querySelector("#approve");
const decline = document.querySelector("#decline");
const keyButtons = document.querySelectorAll("[data-key]");
const actionButtons = document.querySelectorAll("[data-action]");

const phases = {
  unconfigured: "ТВ не настроен",
  idle: "Пульт ждёт подключения",
  searching: "Поиск выбранного ТВ",
  target_found: "Выбранный ТВ обнаружен",
  waiting_for_tv: "Ожидается запрос с ТВ",
  confirmation: "Требуется подтверждение",
  pairing: "ТВ подключился · ожидается сохранение пары",
  bonded: "Пара сохранена",
  link_unverified: "ТВ подключился · шифрование LE ещё не подтверждено",
  encrypted: "Шифрование LE наблюдалось · ожидаются подписки HID",
  subscribed: "Подписки HID получены · кнопки пока недоступны",
  partial_hid: "HID доступен частично",
  ready: "HID готов",
  link_lost: "Связь с ТВ потеряна",
  reconnecting: "Ожидается переподключение ТВ",
};
const outcomes = {
  declined: "Подтверждение отклонено в панели.",
  timed_out: "Истекло время сравнения чисел.",
  bluez_cancelled: "BlueZ отменил запрос подтверждения.",
  bluez_lost: "Связь с BlueZ потеряна. Откройте новое окно, когда Bluetooth будет доступен.",
  agent_released: "BlueZ освободил агент Aurora. Откройте новое окно для повторной попытки.",
  window_expired: "Окно завершилось. Проверьте результат в диагностике.",
  pair_timed_out: "Истекло время запроса Device1.Pair.",
  pair_failed: "BlueZ завершил исходящее сопряжение с ошибкой.",
  peer_disconnected: "ТВ отключился до подтверждения.",
  peer_changed: "BlueZ обновил сведения о выбранном ТВ. Откройте новое окно.",
};
const recoveryOutcomes = {
  waiting: "Идёт наблюдение за восстановлением подключения.",
  ready: "Восстановление завершено.",
  timed_out: "Время наблюдения истекло.",
  cancelled: "Наблюдение отменено.",
  failed: "Восстановление прервано.",
};
const recoveryReasons = {
  waiting_for_host: "Ожидается подключение ТВ по сохранённой паре.",
  link_unverified: "ТВ подключился. Ожидается подтверждение шифрования LE.",
  waiting_for_reports: "Шифрование LE подтверждено. Ожидаются подписки HID.",
  partial_hid: "Доступна часть клавиш. Для полной готовности нужны обе подписки HID.",
  suspended: "ТВ приостановил HID.",
  no_link: "За время окна ТВ не подключился.",
  link_lost: "Связь с ТВ прервалась до готовности HID.",
  no_encrypted_le: "Шифрование LE не подтвердилось.",
  no_notifications: "Полный набор подписок HID не подтвердился.",
  advertisement_released: "BlueZ освободил рекламу до завершения окна.",
  bluez_lost: "Связь с BlueZ потеряна.",
  adapter_powered_off: "Bluetooth-адаптер выключен.",
  peer_changed: "BlueZ обновил сведения о выбранном ТВ.",
  bond_lost: "BlueZ больше не подтверждает сохранённую пару.",
  setup_failed: "Подготовить окно восстановления не удалось.",
  stopped: "HID и пассивное переподключение остановлены.",
  hid_ready: "В этом окне подтверждены шифрование LE и обе подписки HID.",
};

let busy = false;
let decisionBusy = false;
let statusRequest;
let promptLoading = false;
let snapshot = {};
let prompt = null;
let promptGeneration = 0;
let hidePrompt;

function setText(node, text) {
  if (node.textContent !== text) node.textContent = text;
}

function showText(node, text) {
  setText(node, text);
  node.hidden = !text;
}

function passiveStatus(passive) {
  if (passive?.mode === "off") return "Фоновое переподключение выключено.";
  if (passive?.mode === "continuous") return "Фоновое переподключение работает постоянно.";
  if (passive?.mode === "bounded") {
    return Number.isInteger(passive.remaining_seconds)
      ? `Фоновое переподключение · осталось ${passive.remaining_seconds} с.`
      : "Фоновое переподключение работает в ограниченном окне.";
  }
  return "";
}

function renderRecovery(recovery) {
  const outcome = recoveryOutcomes[recovery?.state];
  const reason = recoveryReasons[recovery?.reason];
  showText(recoveryStatus, outcome ? [outcome, reason].filter(Boolean).join(" ") : "");
  const remaining = recovery?.state === "waiting" ? ` · осталось ${recovery.remaining_seconds} с` : "";
  showText(recoveryTiming, outcome ? `Попыток восстановления ${recovery.attempts} · прошло ${recovery.elapsed_seconds} с${remaining}` : "");
}

function render() {
  const status = snapshot;
  const tv = status.tv;
  const bonded = tv?.paired === true && tv?.bonded === true;
  const savedLePair = bonded && tv.le_paired !== false && tv.le_bonded !== false;
  const noBond = tv?.paired === false && tv?.bonded === false && tv.le_paired !== true && tv.le_bonded !== true;
  const encrypted = tv?.connected && tv.le_connected !== false && tv.encrypted_le_observed === true;
  const hasKeys = Boolean(status.ready_keys?.length);
  const fullHid = encrypted && status.protocol === "report" && status.subscribed?.keyboard &&
    status.subscribed?.consumer && !status.suspended && hasKeys;
  const pairingOpen = Boolean(status.pairing_mode);
  const recoveryOpen = status.bond_recovery?.state === "waiting";
  const canStart = status.ok && status.target_configured && !pairingOpen && !recoveryOpen;
  const phase = status.phase === "ready" && !fullHid
    ? hasKeys ? "partial_hid" : encrypted ? "encrypted" : "link_unverified"
    : status.phase;
  setText(state, status.ok ? phases[phase] || "Проверка Bluetooth…" : status.error || "Проверка Bluetooth…");
  if (!status.ok || !status.target_configured || !tv) showText(bondStatus, "");
  else if (savedLePair) showText(bondStatus, "Пара ТВ сохранена в BlueZ.");
  else if (bonded) showText(bondStatus, "BlueZ сохранил запись сопряжения. Для восстановления нужна LE-пара.");
  else if (noBond && tv.known) showText(bondStatus, "Для ТВ пока нет сохранённой пары.");
  else showText(bondStatus, "BlueZ ещё не подтвердил сохранённую пару.");
  showText(passiveReconnect, status.ok ? passiveStatus(status.passive_reconnect) : "");
  renderRecovery(status.bond_recovery);

  if (!status.ok) step.textContent = "";
  else if (!status.target_configured) step.textContent = "Укажите Bluetooth-адрес ТВ в настройках приложения.";
  else if (status.pairing_mode === "recovery" || status.pairing_mode === "incoming") {
    const visible = status.advertising === "pair" || status.advertising === "recover";
    const guidance = visible
      ? "На ТВ откройте «Пульт и аксессуары» → «Добавить устройство» и выберите Aurora TV Remote."
      : "Ожидается завершение текущего подключения. При необходимости отключите Aurora на ТВ, сохранив пару.";
    step.textContent = `${guidance} Осталось ${status.seconds} с.`;
  } else if (fullHid || pairingOpen) {
    step.textContent = "";
  } else if (savedLePair) {
    step.textContent = tv.connected ? "Панель проверяет готовность HID для сохранённой пары."
      : "При необходимости выберите сохранённый Aurora TV Remote в меню «Пульт и аксессуары» на ТВ.";
  } else if (!noBond || !tv.known) {
    step.textContent = "";
  } else step.textContent = "Откройте окно подключения и выберите Aurora TV Remote в списке аксессуаров ТВ.";
  const result = status.last_error || outcomes[status.window_result] || outcomes[status.confirmation_result];
  showText(pairingResult, result || "");
  diagnostics.textContent = JSON.stringify(status, null, 2);
  for (const button of keyButtons) {
    const key = button.dataset.key;
    if (key === "power") button.hidden = !status.power_enabled;
    button.disabled = busy || button.hidden || !status.ready_keys?.includes(key);
  }
  for (const button of actionButtons) {
    const action = button.dataset.action;
    const visible = button.dataset.visible === "true";
    const refreshGatt = button.dataset.refresh === "true";
    if (action === "connect") button.hidden = !(canStart && noBond);
    if (action === "recover_bond") button.hidden = !(canStart && savedLePair && !fullHid);
    if (visible) button.hidden = !(canStart && bonded && !encrypted);
    if (action === "cancel") button.hidden = !pairingOpen;
    if (action === "cancel_recovery") button.hidden = !recoveryOpen;
    button.disabled = busy || button.hidden || (refreshGatt && (!canStart || !savedLePair || tv.connected));
  }
}

function renderConfirmation() {
  confirmation.hidden = !prompt;
  confirmationCode.textContent = prompt?.code || "";
  confirmationTime.textContent = prompt ? `· ${prompt.seconds} с` : "";
  approve.disabled = decline.disabled = decisionBusy || !prompt;
}

async function refreshStatus(force = false) {
  if (statusRequest && !force) return;
  const request = {};
  statusRequest = request;
  try {
    const response = await fetch("api/status", {cache: "no-store"});
    const next = await response.json();
    if (statusRequest === request) snapshot = next;
  } catch {
    if (statusRequest === request) snapshot = {ok: false, error: "Не удалось получить статус приложения"};
  } finally {
    if (statusRequest === request) {
      statusRequest = null;
      render();
    }
  }
}

async function refreshConfirmation() {
  if (promptLoading || decisionBusy) return;
  promptLoading = true;
  const generation = promptGeneration;
  const requested = performance.now();
  try {
    const response = await fetch("api/confirmation", {cache: "no-store"});
    const result = await response.json();
    if (generation !== promptGeneration) return;
    clearTimeout(hidePrompt);
    const remaining = result.confirmation?.remaining_ms - (performance.now() - requested);
    prompt = remaining > 0 ? result.confirmation : null;
    if (prompt) {
      hidePrompt = setTimeout(() => {
        prompt = null;
        renderConfirmation();
      }, remaining);
    }
  } catch {
    if (generation === promptGeneration) prompt = null;
  } finally {
    promptLoading = false;
    renderConfirmation();
  }
}

async function send(action, data) {
  const response = await fetch("api/" + action, {
    method: "POST",
    headers: {"Content-Type": "application/json", "X-Aurora-Action": "1"},
    body: JSON.stringify(data),
  });
  const result = await response.json();
  if (!result.ok) throw new Error(result.error);
}

async function act(action, data = {}) {
  if (busy) return;
  busy = true;
  render();
  message.textContent = "Выполняется…";
  try {
    await send(action, data);
    message.textContent = action === "key" ? "Отчёты отправлены. Проверьте реакцию ТВ." : "";
  } catch (error) {
    message.textContent = error.message || "Приложение не вернуло результат";
  } finally {
    if (action !== "key") await refreshStatus(true);
    busy = false;
    render();
    if (action === "key") await refreshStatus();
  }
}

async function decide(accept) {
  if (!prompt || decisionBusy) return;
  const {id} = prompt;
  promptGeneration += 1;
  clearTimeout(hidePrompt);
  prompt = null;
  decisionBusy = true;
  renderConfirmation();
  try {
    await send("confirm", {id, accept});
    message.textContent = accept ? "Подтверждение отправлено. Дождитесь ответа ТВ." : "Запрос отклонён.";
  } catch (error) {
    message.textContent = error.message || "Решение не было принято";
  } finally {
    decisionBusy = false;
    await refreshConfirmation();
    await refreshStatus();
  }
}

approve.onclick = () => decide(true);
decline.onclick = () => decide(false);
for (const button of keyButtons) {
  button.onclick = () => {
    if (button.hidden || button.disabled) return;
    const key = button.dataset.key;
    if (key === "power" && !window.confirm("Отправить команду переключения питания выбранному ТВ?")) return;
    return act("key", {key});
  };
}
for (const button of actionButtons) {
  button.onclick = () => {
    if (button.hidden || button.disabled) return;
    const {action, refresh, visible} = button.dataset;
    if (visible === "true" && !window.confirm("Повторное сопряжение нужно, если ТВ явно запрашивает новую пару. Открыть окно для выбранного ТВ?")) return;
    return action === "reconnect" ? act(action, {refresh: refresh === "true", visible: visible === "true"}) : act(action);
  };
}
refreshStatus();
refreshConfirmation();
setInterval(refreshStatus, 1500);
setInterval(refreshConfirmation, 1000);
