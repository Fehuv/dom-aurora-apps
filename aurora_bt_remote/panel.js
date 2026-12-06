const state = document.querySelector("#state");
const step = document.querySelector("#step");
const message = document.querySelector("#message");
const toggle = document.querySelector("#bluetooth-toggle");
const diagnostics = document.querySelector("#diagnostics");
const confirmation = document.querySelector("#confirmation");
const confirmationCode = document.querySelector("#confirmation-code");
const confirmationTime = document.querySelector("#confirmation-time");
const approve = document.querySelector("#approve");
const decline = document.querySelector("#decline");
const keyButtons = document.querySelectorAll("[data-key]");
let busy = false;
let decisionBusy = false;
let statusRequest;
let promptLoading = false;
let snapshot = {};
let prompt = null;
let promptGeneration = 0;
let hidePrompt;
let wasReady = false;
let lastEnabled = false;

function setText(node, text) {
  if (node.textContent !== text) node.textContent = text;
}

function render() {
  const status = snapshot;
  const tv = status.tv;
  const hasKeys = Boolean(status.ready_keys?.length);
  const full = status.ok && hasKeys && tv?.connected && tv.le_connected !== false &&
    tv.encrypted_le_observed === true && status.protocol === "report" &&
    status.subscribed?.keyboard && status.subscribed?.consumer && !status.suspended;
  if (typeof status.bluetooth_enabled === "boolean") lastEnabled = status.bluetooth_enabled;
  const enabled = lastEnabled;
  toggle.disabled = busy || decisionBusy || typeof status.bluetooth_enabled !== "boolean" && !status.ok ||
    !status.target_configured && !enabled;
  toggle.setAttribute("aria-pressed", String(enabled));
  setText(toggle, enabled ? "Bluetooth включён" : "Bluetooth выключен");

  const visible = status.pairing_mode && ["pair","recover"].includes(status.advertising);
  let title = "", hint = "";
  if (busy) title = "Настраиваем подключение…";
  else if (!status.ok) title = "Не удалось получить состояние пульта";
  else if (!status.target_configured) title = "Телевизор не настроен";
  else if (full) title = "Подключён";
  else if (hasKeys) title = "Подключён · часть клавиш доступна";
  else if (!enabled) title = "Пульт выключен";
  else if (status.phase === "confirmation") title = "Подтвердите совпадение кода";
  else if (visible) {
    title = "Готов к подключению";
    hint = "На телевизоре откройте «Пульт и аксессуары» → «Добавить устройство» → Aurora TV Remote.";
  } else if (tv?.connected) title = "Подключаем пульт…";
  else {
    title = "Ожидаем телевизор";
    if (!status.pairing_mode) hint = "Если пульт не найден на ТВ, выключите и снова включите Bluetooth здесь.";
  }
  setText(state, title);
  setText(step, hint);
  if (full && !wasReady) setText(message, "");
  wasReady = Boolean(full);
  diagnostics.textContent = JSON.stringify(status, null, 2);
  for (const button of keyButtons) {
    const key = button.dataset.key;
    if (key === "power") button.hidden = !status.power_enabled;
    button.disabled = busy || !status.ok || !enabled || button.hidden || !status.ready_keys?.includes(key);
  }
}

function renderConfirmation() {
  confirmation.hidden = !prompt;
  confirmationCode.textContent = prompt?.code || "";
  confirmationTime.textContent = prompt ? `· ${prompt.seconds} с` : "";
  approve.disabled = decline.disabled = decisionBusy || !prompt;
  render();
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
    message.textContent = "";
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
    message.textContent = accept ? "" : "Запрос отклонён.";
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
toggle.onclick = () => {
  if (toggle.disabled || busy) return;
  const enabled = !lastEnabled;
  // Invalidate any outstanding prompt read on OFF; never accept a code automatically.
  if (!enabled) {
    promptGeneration += 1;
    clearTimeout(hidePrompt);
    prompt = null;
    renderConfirmation();
  }
  return act("bluetooth", {enabled});
};
refreshStatus();
refreshConfirmation();
setInterval(refreshStatus, 1500);
setInterval(refreshConfirmation, 1000);
