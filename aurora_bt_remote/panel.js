const state = document.querySelector("#state");
const step = document.querySelector("#step");
const message = document.querySelector("#message");
const pairingResult = document.querySelector("#pairing-result");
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

let busy = false;
let decisionBusy = false;
let statusLoading = false;
let promptLoading = false;
let snapshot = {};
let prompt = null;
let promptGeneration = 0;
let hidePrompt;

function render() {
  const status = snapshot;
  const bonded = status.tv?.bonded;
  const ready = Boolean(status.ready_keys?.length);
  const waiting = status.pairing_mode || status.advertising === "reconnect";
  state.textContent = status.ok ? phases[status.phase] : status.error || "Проверка Bluetooth…";
  if (!status.ok || ready) step.textContent = "";
  else if (!status.target_configured) step.textContent = "Укажите Bluetooth-адрес ТВ в настройках приложения.";
  else if (status.pairing_mode === "recovery" || status.pairing_mode === "incoming") {
    const visible = status.advertising === "pair" || status.advertising === "recover";
    const guidance = visible
      ? "На ТВ откройте «Пульт и аксессуары» → «Добавить устройство» и выберите Aurora TV Remote."
      : "Ожидается завершение текущего подключения. При необходимости отключите Aurora на ТВ, сохранив пару.";
    step.textContent = `${guidance} Осталось ${status.seconds} с.`;
  } else if (status.advertising === "reconnect") {
    step.textContent = "На ТВ выберите сохранённый Aurora TV Remote. Если ТВ просит создать пару заново, закройте окно и выберите «Восстановить пару».";
  } else if (bonded) {
    step.textContent = "Сначала попробуйте подключить сохранённый пульт. «Восстановить пару» откроет поиск на ТВ для повторного сопряжения.";
  } else step.textContent = "Откройте окно подключения и выберите Aurora TV Remote в списке аксессуаров ТВ.";
  const result = status.last_error || outcomes[status.window_result] || outcomes[status.confirmation_result];
  pairingResult.textContent = result || "";
  pairingResult.hidden = !result;
  diagnostics.textContent = JSON.stringify(status, null, 2);
  for (const button of keyButtons) {
    const key = button.dataset.key;
    if (key === "power") button.hidden = !status.power_enabled;
    button.disabled = busy || !status.ready_keys?.includes(key);
  }
  for (const button of actionButtons) {
    const action = button.dataset.action;
    const visible = button.dataset.visible === "true";
    const refreshGatt = button.dataset.refresh === "true";
    if (action === "connect") {
      button.hidden = ready || Boolean(waiting);
      button.textContent = bonded ? "Подключить сохранённый пульт" : "Начать сопряжение";
    }
    if (visible) button.hidden = !bonded || ready || Boolean(waiting);
    if (action === "cancel") button.hidden = !waiting;
    button.disabled = busy || (action === "connect" && !status.target_configured) ||
      (refreshGatt && (!bonded || status.tv?.connected || Boolean(status.pairing_mode)));
  }
}

function renderConfirmation() {
  confirmation.hidden = !prompt;
  confirmationCode.textContent = prompt?.code || "";
  confirmationTime.textContent = prompt ? `· ${prompt.seconds} с` : "";
  approve.disabled = decline.disabled = decisionBusy || !prompt;
}

async function refreshStatus() {
  if (statusLoading) return;
  statusLoading = true;
  try {
    const response = await fetch("api/status", {cache: "no-store"});
    snapshot = await response.json();
  } catch {
    snapshot = {ok: false, error: "Не удалось получить статус приложения"};
  } finally {
    statusLoading = false;
    render();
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
    busy = false;
    render();
    await refreshStatus();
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
    const key = button.dataset.key;
    if (key === "power" && !window.confirm("Отправить команду переключения питания выбранному ТВ?")) return;
    return act("key", {key});
  };
}
for (const button of actionButtons) {
  button.onclick = () => act(button.dataset.action, {
    refresh: button.dataset.refresh === "true",
    visible: button.dataset.visible === "true",
  });
}
refreshStatus();
refreshConfirmation();
setInterval(refreshStatus, 1500);
setInterval(refreshConfirmation, 1000);
