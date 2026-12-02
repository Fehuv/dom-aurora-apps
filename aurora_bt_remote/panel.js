const state = document.querySelector("#state");
const message = document.querySelector("#message");
const diagnostics = document.querySelector("#diagnostics");
const keyButtons = document.querySelectorAll("[data-key]");
const actionButtons = document.querySelectorAll("[data-action]");
let busy = false;
let generation = 0;
let snapshot = {};

function render() {
  const status = snapshot;
  const labels = [];
  if (!status.ok) labels.push(status.error || "Статус Bluetooth недоступен");
  else {
    labels.push(status.registered ? "HID зарегистрирован" : "HID выключен");
    if (!status.target_configured) labels.push("укажите адрес ТВ");
    else if (status.tv?.connected) labels.push(status.ready_keys?.length ? "ТВ подключён · HID готов" : "ТВ подключён · ожидание HID");
    else if (status.tv?.bonded) labels.push("bond сохранён");
    else if (status.tv?.known) labels.push("ТВ обнаружен");
    else if (status.discovery_owned) labels.push("поиск ТВ со стороны HA");
    if (status.advertising === "pair") labels.push("окно " + status.seconds + " с");
    if (status.advertising === "reconnect") labels.push("ожидание переподключения");
    if (status.pairing_mode === "recovery") labels.push("восстановление сопряжения " + status.seconds + " с");
  }
  state.textContent = labels.join(" · ");
  diagnostics.textContent = JSON.stringify(status, null, 2);
  for (const button of keyButtons) {
    button.disabled = busy || !status.ready_keys?.includes(button.dataset.key);
  }
  for (const button of actionButtons) {
    const action = button.dataset.action;
    const needsTarget = action === "pair" || action === "pair_selected" || action === "reconnect";
    const cannotReconnect = action === "reconnect" && !status.tv?.bonded;
    const cannotPair = action === "pair_selected" &&
      (status.pairing_mode !== "outgoing" || !status.tv?.known || status.tv?.paired);
    const cannotRefresh = button.dataset.refresh === "true" &&
      (status.tv?.connected || !status.tv?.bonded);
    button.disabled = busy || (needsTarget && !status.target_configured) || cannotPair || cannotRefresh || cannotReconnect;
  }
}

async function refresh() {
  if (busy) return;
  const revision = generation;
  let result;
  try {
    const response = await fetch("api/status", {cache: "no-store"});
    result = await response.json();
  } catch {
    result = {ok: false, error: "Не удалось получить статус дополнения"};
  }
  if (revision === generation) {
    snapshot = result;
    render();
  }
}

async function act(action, data = {}) {
  if (busy) return;
  busy = true;
  generation += 1;
  render();
  message.textContent = "Выполняется…";
  try {
    const response = await fetch("api/" + action, {
      method: "POST",
      headers: {"Content-Type": "application/json", "X-Aurora-Action": "1"},
      body: JSON.stringify(data),
    });
    const result = await response.json();
    message.textContent = result.ok
      ? (action === "key" ? "Отчёты отправлены. Проверьте реакцию ТВ." : "Действие выполнено")
      : result.error;
  } catch {
    message.textContent = "Дополнение не вернуло результат";
  } finally {
    busy = false;
    await refresh();
  }
}

for (const button of keyButtons) button.onclick = () => act("key", {key: button.dataset.key});
for (const button of actionButtons) {
  button.onclick = () => act(button.dataset.action, {
    incoming: button.dataset.incoming === "true",
    refresh: button.dataset.refresh === "true",
    visible: button.dataset.visible === "true",
  });
}
refresh();
setInterval(refresh, 2500);
