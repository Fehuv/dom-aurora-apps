const DOMAIN = "yandex_smart_home_manager";

const SOURCE = { station_cache: "Кеш Yandex Station", official_api: "Официальный API" };
const STATUS = { online: "В сети", offline: "Недоступно", unknown: "Неизвестно", no_data: "Нет данных" };
const FRESH = { fresh: "Актуальный снимок", stale: "Устаревший снимок", unverified: "Свежесть неизвестна", no_data: "Нет снимка" };
const CONFIDENCE = { high: "Высокая", medium: "Средняя", low: "Низкая", none: "Нет совпадения" };
const COVERAGE = {
  summary_only: "Только список", triggers_only: "Известны триггеры",
  dependencies_available: "Зависимости доступны", partial_dependencies: "Частичные зависимости",
};
const KIND = { physical: "Физическое", virtual: "Виртуальное", child_channel: "Дочерний канал", unknown: "Неизвестно" };
const REASON = {
  external_entity_id_with_ha_provider: "Внешний ID совпал с entity_id, провайдер связан с HA",
  external_entity_id: "Внешний ID совпал с entity_id, происхождение провайдера не подтверждено",
  external_unique_id_with_metadata: "Внешний ID совпал с unique_id при подтверждающих метаданных",
  manufacturer_and_model_only: "Совпадают производитель и модель. Нужна проверка",
  multiple_cloud_records_share_entity: "На одну сущность HA ссылаются несколько облачных записей",
  no_reliable_identifier: "Недостаточно данных для достоверного сопоставления",
  room_id_unresolved: "ID комнаты не найден в снимке",
  conflicting_room_membership: "Данные об участии в комнатах противоречат друг другу",
  conflicting_household: "Дом устройства отличается от дома его комнаты",
  ambiguous_room_name: "В доме есть несколько комнат с этим именем",
  room_label_only: "Комната сопоставлена по подписи в пределах дома",
};
const FINDING = {
  offline_device: "Недоступное устройство", provider_unknown: "Провайдер неизвестен",
  location_mismatch: "Несоответствие дома или комнаты", ha_area_name_differs: "Названия комнаты и зоны HA различаются",
  possibly_stale_virtual: "Возможно устаревшая виртуальная сущность", unresolved_parent: "Родительское устройство не найдено",
  unresolved_group: "Группа не найдена", same_device_name: "Совпадающие имена устройств",
  possible_cross_provider_duplicate: "Возможный дубль у разных провайдеров", shared_ha_entity: "Общая сущность Home Assistant",
  unresolved_group_members: "Состав группы разрешён частично", broken_scenario_dependency: "Сломанная зависимость сценария",
  unresolved_scenario_dependency: "Ссылка сценария не разрешена", scenario_conflict: "Противоположные действия на один триггер",
  possible_scenario_conflict: "Возможный конфликт сценариев",
};
const ERRORS = {
  unauthorized: "Требуется повторная авторизация Яндекса", forbidden: "Яндекс не разрешил чтение данных",
  oauth_credentials_missing: "Учётные данные приложения OAuth отсутствуют",
  oauth_scope_invalid: "OAuth требует разрешение iot:view",
  rate_limited: "Яндекс ограничил частоту запросов", timeout: "Источник не ответил вовремя",
  upstream_error: "Ошибка сервера Яндекса", connection_error: "Не удалось подключиться к источнику",
  oauth_unavailable: "Не удалось связаться с Яндекс OAuth", invalid_response: "Неожиданный формат ответа",
  devices_missing: "Источник не вернул массив устройств", cooldown: "Действует ограничение частоты обновления",
  station_not_loaded: "Yandex Station ещё не загружена", station_version_unsupported: "Версия Yandex Station ещё не проверена",
  station_cache_unavailable: "В памяти Yandex Station нет доступного снимка",
  body_limit: "Ответ превышает лимит размера", row_limit: "Превышен лимит записей",
  snapshot_limit: "Снимок превышает лимит хранения", unexpected_http_status: "Источник вернул неожиданный статус",
  snapshot_changed: "Снимок обновился. Повторите операцию с актуальными данными.",
  integration_unloaded: "Интеграция сейчас недоступна", record_not_found: "Запись не найдена в этом снимке",
};
const WARNINGS = {
  station_cache_unverified: "Состав и свежесть кеша Station не подтверждены",
  scenario_details_incomplete: "Шаги части сценариев недоступны",
  scenario_schema_partial: "Часть зависимостей представлена в неизвестном формате",
  scenarios_missing: "Источник не предоставил список сценариев",
  households_missing: "Источник не предоставил перечень домов",
  rooms_missing: "Источник не предоставил перечень комнат",
  groups_missing: "Источник не предоставил перечень групп",
  unsupported_pagination: "Источник вернул неизвестный формат следующей страницы",
  pagination_loop: "Источник повторил курсор страницы", page_limit: "Достигнут предел страниц",
  finding_limit: "Достигнут предел результатов аудита",
};
const TABS = {
  devices: ["Устройства", "list_devices"],
  scenarios: ["Сценарии", "list_scenarios"],
  findings: ["Находки", "audit"],
};
const DEVICE_COLUMNS = [
  ["name", "Устройство"], ["household_name", "Дом"], ["room_name", "Комната"],
  ["source", "Источник"], ["provider_name", "Провайдер"], ["availability", "Статус"],
  ["kind", "Тип"], ["model", "Модель"], ["external_id", "Внешний ID"], ["id", "ID менеджера"],
];
const PAGE_SIZE = 50;
const EXPORT_PAGE_SIZE = 200;

function escape(value) {
  return String(value ?? "—").replace(/[&<>"']/g, (char) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[char]);
}

function options(values, all) {
  return `<option value="">${escape(all)}</option>` + Object.entries(values)
    .map(([value, name]) => `<option value="${escape(value)}">${escape(name)}</option>`).join("");
}

function displayDate(value) {
  return value ? new Date(value).toLocaleString("ru-RU") : "—";
}

function csvCell(value) {
  const text = String(value ?? "");
  const protectedText = /^[\s]*[=+@\-]|^[\t\r\n]/.test(text) ? "'" + text : text;
  return '"' + protectedText.replace(/"/g, '""') + '"';
}

function download(name, text, mime) {
  const url = URL.createObjectURL(new Blob([text], { type: mime }));
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

const styles = `
  :host {
    display:block; height:100%; overflow:auto; color:var(--primary-text-color,#202b32);
    background:var(--primary-background-color,#f3f5f4); font-family:inherit;
    --ink:var(--primary-text-color,#202b32); --muted:var(--secondary-text-color,#536269);
    --surface:var(--card-background-color,#fff); --line:var(--divider-color,#dce4e2);
    --accent:#176854; --accent-dark:#104b3e; --soft:color-mix(in srgb,#43bb91 14%,var(--surface));
  }
  * { box-sizing:border-box; }
  button,input,select { font:inherit; }
  button { cursor:pointer; }
  button:disabled { opacity:.5; cursor:default; }
  button:focus-visible,input:focus-visible,select:focus-visible,summary:focus-visible {
    outline:2px solid #399d86; outline-offset:3px;
  }
  main { width:min(100%,1440px); margin:auto; padding:24px clamp(14px,4vw,48px) 48px; }
  .hero { border-radius:20px; color:#f6faf8; background:linear-gradient(115deg,#112c28,#16483f); padding:clamp(18px,3vw,34px); }
  .hero-top,.section-head,.toolbar,.pager,.status-row { display:flex; align-items:center; justify-content:space-between; gap:12px; flex-wrap:wrap; }
  .hero-heading { display:flex; align-items:center; gap:12px; }
  ha-menu-button { color:inherit; }
  h1,h2,h3,p { margin:0; }
  h1 { font-size:clamp(27px,4vw,43px); letter-spacing:-.04em; font-weight:710; }
  h2 { font-size:22px; letter-spacing:-.02em; }
  h3 { font-size:17px; }
  .readonly { display:inline-flex; align-items:center; background:#275c50; color:#edf9f3; font-size:13px;
    border-radius:20px; font-weight:650; padding:6px 12px; margin-top:7px; }
  .button,.tab,.link {
    color:var(--ink); background:var(--surface); border:1px solid var(--line); border-radius:9px;
    min-height:40px; padding:8px 13px; font-weight:600;
  }
  .button:hover,.tab:hover { background:var(--soft); }
  .primary { color:white; background:var(--accent); border-color:transparent; }
  .primary:hover { color:white; background:var(--accent-dark); }
  .metrics { display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:12px; margin:15px 0; }
  .metric,.sources,.content { background:var(--surface); border:1px solid var(--line); border-radius:14px; }
  .metric { padding:15px 20px; }
  .metric strong { display:block; font-size:29px; line-height:1.15; font-weight:690; letter-spacing:-.04em; }
  .metric span,.secondary,.hint,.pager,.detail-label { color:var(--muted); font-size:13px; }
  .sources { padding:15px 18px; margin-bottom:18px; }
  .status-row { padding-top:8px; align-items:baseline; }
  .status-row strong { margin-right:12px; }
  .source-meta,.controls,.view-mode { display:flex; flex-wrap:wrap; gap:8px; align-items:center; }
  .hint { margin-top:9px; line-height:1.5; }
  .coverage-details { margin:8px 0 0; padding:0; border:0; }
  .coverage-details summary { padding:0; color:var(--muted); font-size:13px; }
  .warning { color:#9b520b; }
  @media (prefers-color-scheme:dark) { .warning { color:#e4ab6c; } }
  nav { display:flex; gap:4px; padding:10px 12px 0; border-bottom:1px solid var(--line); }
  .tab { background:transparent; border:0; border-bottom:3px solid transparent; border-radius:8px 8px 0 0; }
  .tab[aria-selected="true"] { border-color:#2b967b; background:var(--soft); }
  .section-head { padding:17px 18px 10px; }
  .toolbar { padding:4px 18px 13px; align-items:flex-end; }
  .filters { display:flex; gap:9px; flex-wrap:wrap; align-items:flex-end; flex:1; }
  label { display:grid; gap:4px; font-weight:600; color:var(--muted); font-size:12px; }
  label.search { flex:1 1 175px; min-width:130px; max-width:370px; }
  input,select { min-width:0; max-width:100%; min-height:40px; border:1px solid var(--line); border-radius:9px;
    padding:7px 10px; color:var(--ink); background:var(--surface); }
  [hidden] { display:none !important; }
  .table-wrap { width:100%; overflow:auto; }
  table { width:100%; border-collapse:collapse; text-align:left; font-size:14px; }
  th { font-size:12px; color:var(--muted); background:var(--soft); }
  th,td { border-bottom:1px solid var(--line); padding:12px 15px; vertical-align:top; }
  td:first-child,th:first-child { padding-left:18px; }
  .link { border:0; min-height:0; padding:0; color:var(--ink); text-align:left; background:transparent;
    text-decoration:underline; text-decoration-color:#519482; text-underline-offset:3px; overflow-wrap:anywhere; }
  .secondary { display:block; margin-top:4px; overflow-wrap:anywhere; }
  .pill { display:inline-block; white-space:nowrap; border-radius:18px; background:var(--soft);
    font-size:12px; font-weight:650; padding:4px 8px; }
  .pill.offline { background:color-mix(in srgb,#f18347 17%,var(--surface)); }
  .pill.no_data,.pill.unknown { background:color-mix(in srgb,#849594 15%,var(--surface)); }
  .pager { padding:10px 18px; }
  .empty { color:var(--muted); padding:22px 18px; border-top:1px solid var(--line); }
  #notice { margin:0 0 12px; padding:11px 14px; border:1px solid var(--line); background:var(--surface); border-radius:9px; }
  .tree { padding:4px 18px 16px; }
  details { margin:6px 0; padding:7px 11px; border:1px solid var(--line); border-radius:8px; }
  summary { cursor:pointer; font-weight:600; padding:3px; overflow-wrap:anywhere; }
  .tree ul { padding-left:20px; margin:7px 0; }
  .tree li { padding:4px 0; }
  dialog { width:min(660px,calc(100vw - 24px)); max-height:88vh; overflow:auto;
    padding:20px; border:1px solid var(--line); border-radius:15px; background:var(--surface); color:var(--ink); }
  dialog::backdrop { background:#091b19aa; }
  dialog h2,dialog dd { overflow-wrap:anywhere; }
  dialog dl { display:grid; grid-template-columns:minmax(105px,1fr) minmax(0,2fr); gap:9px 14px; }
  dialog dd { margin:0; }
  dialog section { margin:16px 0; }
  dialog ul { padding-left:20px; }
  dialog li { padding:3px 0; overflow-wrap:anywhere; }
  pre { margin:8px 0 0; white-space:pre-wrap; overflow-wrap:anywhere; font-size:12px;
    padding:11px; background:var(--soft); border-radius:8px; }
  @media (max-width:760px) {
    main { padding-top:12px; }
    .metrics { grid-template-columns:repeat(2,minmax(0,1fr)); gap:8px; margin:10px 0; }
    .metric { display:flex; align-items:baseline; gap:9px; padding:9px 13px; }
    .hero .controls { gap:6px; }
    .hero .controls .button { padding:7px 9px; font-size:12px; }
    th,td { white-space:normal; min-width:108px; padding:9px 11px; }
    td:first-child,th:first-child { min-width:155px; }
    .section-head,.toolbar,.pager { padding-left:12px; padding-right:12px; }
    .filters { flex-basis:100%; }
    .view-mode { width:100%; }
  }
`;

class InventoryPanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this.tab = "devices";
    this.mode = "table";
    this.offset = 0;
    this.serial = 0;
  }

  set hass(value) {
    this._hass = value;
    const menu = this.shadowRoot.querySelector("ha-menu-button");
    if (menu) menu.hass = value;
    if (this.isConnected && !this.summary && !this.initializing) this.load();
  }

  set narrow(value) {
    this._narrow = value;
    const menu = this.shadowRoot.querySelector("ha-menu-button");
    if (menu) menu.narrow = value;
  }

  connectedCallback() {
    if (this.shadowRoot.children.length) return;
    this.shadowRoot.innerHTML = `<style>${styles}</style>
      <main>
        <header class="hero"><div class="hero-top"><div class="hero-heading">
          <ha-menu-button></ha-menu-button><div><h1>Умный дом Яндекса</h1>
          <span class="readonly">Только чтение</span></div></div>
          <div class="controls"><button class="button" id="json">JSON</button>
            <button class="button" id="csv">CSV устройств</button>
            <button class="button primary" id="refresh">Обновить снимок</button></div>
        </div></header>
        <div class="metrics" id="metrics"></div>
        <section class="sources" aria-label="Источники"><h3>Источники данных</h3><div id="sources"></div></section>
        <p id="notice" role="status" aria-live="polite" hidden></p>
        <section class="content">
          <nav role="tablist" aria-label="Инвентаризация">${Object.entries(TABS).map(([id, [title]]) =>
            `<button class="tab" role="tab" data-tab="${id}" id="tab-${id}" aria-controls="panel" aria-selected="false">${title}</button>`
          ).join("")}</nav>
          <div id="panel" role="tabpanel">
            <div class="section-head"><h2 id="heading"></h2>
              <div class="view-mode" id="mode">
                <button class="button" id="table" aria-pressed="true">Таблица</button>
                <button class="button" id="tree" aria-pressed="false">По комнатам</button>
              </div></div>
            <div class="toolbar"><div class="filters">
              <label class="search">Поиск<input id="search" type="search" maxlength="120" placeholder="Имя, модель или ID"></label>
              <label>Источник<select id="source">${options(SOURCE, "Все источники")}</select></label>
              <label id="availability-label">Статус<select id="availability">${options(STATUS, "Все статусы")}</select></label>
              <label id="provider-label">Провайдер<select id="provider">${options({}, "Все провайдеры")}</select></label>
              <label id="scenario-label">Тип сценария<select id="scenario-type">${options({
                regular: "Обычные", station_service: "Служебные Station",
              }, "Все типы")}</select></label>
              <label id="confidence-label">Уверенность<select id="confidence">${options({
                high: CONFIDENCE.high, medium: CONFIDENCE.medium, low: CONFIDENCE.low,
              }, "Любая")}</select></label>
            </div></div>
            <div id="results" aria-live="polite"></div>
            <div class="pager"><span id="page"></span><div class="controls">
              <button class="button" id="prev">Назад</button>
              <button class="button" id="next">Далее</button>
            </div></div>
          </div>
        </section>
        <dialog id="detail" aria-labelledby="detail-title">
          <div class="section-head"><h2 id="detail-title"></h2><form method="dialog"><button class="button">Закрыть</button></form></div>
          <div id="detail-body"></div>
        </dialog>
      </main>`;
    this.shadowRoot.addEventListener("click", this.click.bind(this));
    this.shadowRoot.querySelector("nav").addEventListener("keydown", (event) => {
      if (!["ArrowLeft", "ArrowRight"].includes(event.key)) return;
      const selection = Object.keys(TABS);
      const shift = event.key === "ArrowRight" ? 1 : -1;
      const tab = selection[(selection.indexOf(this.tab) + shift + selection.length) % selection.length];
      this.select(tab);
      this.$(`tab-${tab}`).focus();
      event.preventDefault();
    });
    this.$("search").addEventListener("input", () => {
      clearTimeout(this.searchTimer);
      this.searchTimer = setTimeout(() => this.applyFilters(), 250);
    });
    for (const id of ["source", "availability", "provider", "scenario-type", "confidence"]) {
      this.$(id).addEventListener("change", () => this.applyFilters());
    }
    const menu = this.shadowRoot.querySelector("ha-menu-button");
    menu.hass = this._hass;
    menu.narrow = this._narrow;
    this.select("devices", false);
    if (this._hass) this.load();
  }

  $(id) {
    return this.shadowRoot.getElementById(id);
  }

  request(operation, data = {}) {
    return this._hass.callWS({ type: DOMAIN + "/read", operation, data });
  }

  note(message = "") {
    this.$("notice").textContent = message;
    this.$("notice").hidden = !message;
  }

  error(error) {
    this.note(ERRORS[error?.code] ?? "Не удалось выполнить запрос. Проверьте подключение к Home Assistant.");
  }

  async load() {
    this.initializing = true;
    try {
      this.summary = await this.request("inventory_summary");
      this.renderSummary();
      await Promise.all([this.loadPage(), this.loadProviders()]);
    } catch (error) {
      this.error(error);
    } finally {
      this.initializing = false;
    }
  }

  async loadProviders() {
    const providers = await this.collect("inventory_summary", { collection: "providers" }, this.summary.revision);
    const previous = this.$("provider").value;
    this.$("provider").innerHTML = options(Object.fromEntries(providers.map((provider) => [
      provider.id, provider.name || ("ID " + provider.source_id),
    ])), "Все провайдеры");
    if (providers.some((provider) => provider.id === previous)) this.$("provider").value = previous;
  }

  renderSummary() {
    const { counts, sources, warnings } = this.summary;
    const metrics = [["households", "Дома"], ["devices", "Устройства"], ["scenarios", "Сценарии"], ["findings", "Находки"]];
    const data = sources.some((source) => source.read_at);
    this.$("metrics").innerHTML = metrics.map(([key, title]) =>
      `<div class="metric"><strong>${data && (counts[key] || !warnings.includes(key + "_missing")) ? counts[key] : "—"}</strong><span>${title}</span></div>`
    ).join("");
    this.$("sources").innerHTML = sources.map((source) => `<div class="status-row"><div>
      <strong>${escape(SOURCE[source.source])}</strong><span class="pill">${escape(FRESH[source.freshness])}</span>
      ${source.partial ? '<span class="pill">Частичные данные</span>' : ""}
      </div><span class="secondary">Считано в HA ${escape(displayDate(source.read_at))}</span></div>
      ${source.error ? `<p class="hint warning">${escape(ERRORS[source.error] ?? source.error)}
        ${source.next_attempt ? ` · следующее чтение с ${escape(displayDate(source.next_attempt))}` : ""}</p>` : ""}
      ${source.storage_error ? '<p class="hint warning">Кеш на диске недоступен</p>' : ""}`
    ).join("") || '<p class="hint">Источники ещё загружаются</p>';
    if (warnings.length) this.$("sources").insertAdjacentHTML("beforeend",
      `<details class="coverage-details"><summary>Ограничения источников · ${warnings.length}</summary>
        <p class="hint">${warnings.map((warning) => escape(WARNINGS[warning] ?? warning)).join(" · ")}</p></details>`);
  }

  select(tab, reload = true) {
    this.tab = tab;
    this.offset = 0;
    this.$("heading").textContent = TABS[tab][0];
    this.$("panel").setAttribute("aria-labelledby", `tab-${tab}`);
    for (const name of Object.keys(TABS)) {
      this.$(`tab-${name}`).setAttribute("aria-selected", String(tab === name));
      this.$(`tab-${name}`).tabIndex = tab === name ? 0 : -1;
    }
    this.$("mode").hidden = tab !== "devices";
    this.$("availability-label").hidden = tab !== "devices";
    this.$("provider-label").hidden = tab !== "devices";
    this.$("scenario-label").hidden = tab !== "scenarios";
    this.$("confidence-label").hidden = tab !== "findings";
    if (reload) {
      this.note();
      this.loadPage();
    }
  }

  applyFilters() {
    this.offset = 0;
    this.loadPage();
  }

  filters() {
    const data = {};
    const fields = [["search", "search"], ["source", "source"]];
    if (this.tab === "devices") fields.push(["availability", "availability"], ["provider", "provider_id"]);
    if (this.tab === "scenarios") fields.push(["scenario-type", "scenario_type"]);
    if (this.tab === "findings") fields.push(["confidence", "confidence"]);
    for (const [id, key] of fields) {
      const value = this.$(id).value.trim();
      if (value) data[key] = value;
    }
    return data;
  }

  async loadPage() {
    const serial = ++this.serial;
    const tab = this.tab;
    this.$("results").setAttribute("aria-busy", "true");
    this.$("prev").disabled = true;
    this.$("next").disabled = true;
    try {
      const result = await this.request(TABS[tab][1], {
        ...this.filters(), offset: this.offset, limit: PAGE_SIZE,
      });
      if (serial !== this.serial) return;
      this.result = result;
      this.renderPage();
    } catch (error) {
      if (serial === this.serial) {
        this.$("results").replaceChildren();
        this.error(error);
      }
    } finally {
      if (serial === this.serial) this.$("results").removeAttribute("aria-busy");
    }
  }

  renderPage() {
    const { items, offset, total, next_offset: next } = this.result;
    this.$("page").textContent = total ? `${offset + 1}–${offset + items.length} из ${total}` : "0 записей";
    this.$("prev").disabled = offset === 0;
    this.$("next").disabled = next === null;
    if (!items.length) {
      this.$("results").innerHTML = '<div class="empty">В снимке нет записей по этим условиям.</div>';
    } else if (this.tab === "devices" && this.mode === "tree") {
      this.$("results").innerHTML = this.tree(items);
    } else {
      this.$("results").innerHTML = this.table(items);
    }
  }

  itemLink(type, id, label) {
    return `<button class="link" data-detail="${escape(type)}" data-id="${escape(id)}">${escape(label || "Без имени")}</button>`;
  }

  table(items) {
    let columns;
    if (this.tab === "devices") columns = ["Устройство", "Дом", "Комната", "Провайдер / источник", "Статус", "Связь с HA"];
    if (this.tab === "scenarios") columns = ["Сценарий", "Источник", "Состояние", "Зависимости"];
    if (this.tab === "findings") columns = ["Находка", "Источник", "Уверенность", "Связанные записи"];
    return `<div class="table-wrap" tabindex="0" aria-label="Таблица результатов"><table><thead><tr>${columns
      .map((column) => `<th scope="col">${column}</th>`).join("")}</tr></thead><tbody>${items.map((item) => {
      let cells;
      if (this.tab === "devices") {
        cells = [this.itemLink("device", item.id, item.name) + `<span class="secondary">${escape(item.model || KIND[item.kind])}</span>`,
          escape(item.household_name), escape(item.room_name),
          escape(item.provider_name ?? (item.provider_id ? "Провайдер по ID" : "Провайдер неизвестен")) +
            `<span class="secondary">${escape(SOURCE[item.source])}</span>`,
          `<span class="pill ${escape(item.availability)}">${escape(STATUS[item.availability])}</span>`,
          escape(item.ha.entity?.entity_id ?? CONFIDENCE[item.ha.confidence])];
      } else if (this.tab === "scenarios") {
        cells = [this.itemLink("scenario", item.id, item.name) +
          (item.station_service ? '<span class="secondary">Служебный Station</span>' : ""),
          escape(SOURCE[item.source]), item.enabled === null ? "Неизвестно" : item.enabled ? "Активен" : "Отключён",
          escape(COVERAGE[item.coverage])];
      } else {
        cells = [this.itemLink("finding", item.id, FINDING[item.code] ?? item.code), escape(SOURCE[item.source]),
          `<span class="pill">${escape(CONFIDENCE[item.confidence])}</span>`, escape(item.related_count)];
      }
      return `<tr>${cells.map((cell) => `<td>${cell}</td>`).join("")}</tr>`;
    }).join("")}</tbody></table></div>`;
  }

  tree(items) {
    const houses = new Map();
    for (const item of items) {
      const houseKey = item.household_id || item.account_id;
      if (!houses.has(houseKey)) houses.set(houseKey, { name: item.household_id ? item.household_name || "Дом без имени" : "Дом без подтверждённых данных", rooms: new Map() });
      const { rooms } = houses.get(houseKey);
      if (!rooms.has(item.room_id)) rooms.set(item.room_id, { name: item.room_id ? item.room_name || "Комната без имени" : "Комната не определена", devices: [] });
      rooms.get(item.room_id).devices.push(item);
    }
    return `<div class="tree">${[...houses.values()].map(({ name, rooms }) =>
      `<details open><summary>${escape(name)}</summary>${[...rooms.values()].map(({ name: room, devices }) =>
        `<details open><summary>${escape(room)} <span class="pill">${devices.length}</span></summary>
        <ul>${devices.map((device) => `<li>${this.itemLink("device", device.id, device.name)} ·
          ${escape(STATUS[device.availability])}
          ${!device.room_id && device.room_name ? " · " + escape(device.room_name) : ""}
          ${!device.household_id && device.household_name ? " · " + escape(device.household_name) : ""}</li>`).join("")}</ul></details>`
      ).join("")}</details>`
    ).join("")}</div>`;
  }

  fields(entries) {
    return `<dl>${entries.map(([key, value]) => `<dt class="detail-label">${escape(key)}</dt><dd>${escape(value)}</dd>`).join("")}</dl>`;
  }

  links(items, empty) {
    return items.length ? `<ul>${items.map((item) => `<li>${item}</li>`).join("")}</ul>` : `<p class="hint">${escape(empty)}</p>`;
  }

  async detail(type, id) {
    const dialog = this.$("detail");
    const revision = this.result?.revision;
    try {
      const item = type === "finding" ? this.result.items.find((row) => row.id === id) :
        (await this.request(`get_${type}`, { id, ...(revision ? { revision } : {}) })).item;
      if (!item) return;
      this.$("detail-title").textContent = item.name ?? FINDING[item.code] ?? item.code ?? "Без имени";
      const header = [["Источник", SOURCE[item.source]], ["ID менеджера", item.id]];
      if (type === "device") {
        this.$("detail-body").innerHTML = this.fields([...header,
          ["ID источника", item.source_id], ["Внешний ID", item.external_id], ["Дом", item.household_name],
          ["Комната", item.room_name], ["Вид", KIND[item.kind]], ["Тип Яндекса", item.type], ["Статус", STATUS[item.availability]],
          ["Производитель", item.manufacturer], ["Модель", item.model], ["Провайдер", item.provider_name ?? item.provider_id],
          ["Канал", item.channel], ["Родительское устройство", item.parent_id], ["Шлюз", item.hub_id],
          ["Entity ID HA", item.ha.entity?.entity_id], ["Интеграция HA", item.ha.entity?.integration],
          ["Device ID HA", item.ha.entity?.device_id], ["Зона HA", item.ha.entity?.area],
          ["Уверенность сопоставления", CONFIDENCE[item.ha.confidence]], ["Основание", REASON[item.ha.reason]],
          ["Расположение", item.location_evidence.map((reason) => REASON[reason]).join("; ") || null],
        ]) + `<section><h3>Сценарии · ${item.scenario_count}</h3>
          ${this.links(item.scenarios.map((scenario) => this.itemLink("scenario", scenario.id, scenario.name)),
            "В доступных данных ссылки на устройство отсутствуют.")}</section>`;
      } else if (type === "scenario") {
        this.$("detail-body").innerHTML = this.fields([...header, ["ID источника", item.source_id],
          ["Полнота данных", COVERAGE[item.coverage]], ["Служебный Station", item.station_service ? "Да" : "Не подтверждено"],
        ]) + `<section><h3>Известные зависимости</h3>${this.links(item.references.map((ref) =>
          escape(ref.section) + " · " + (ref.target_id && ["device", "scenario"].includes(ref.target_type) ?
            this.itemLink(ref.target_type, ref.target_id, ref.source_id) : escape(ref.source_id)) +
            (ref.target_id ? "" : " · ссылка не разрешена")
        ), "В снимке нет данных о ссылках.")}</section>` +
          [["Триггеры", item.triggers], ["Условия", item.conditions], ["Действия", item.actions]].map(([label, rows]) =>
            `<details><summary>${label} · ${rows.length}</summary><pre>${escape(JSON.stringify(rows, null, 2))}</pre></details>`
          ).join("");
      } else {
        this.$("detail-body").innerHTML = this.fields([...header, ["Уверенность", CONFIDENCE[item.confidence]],
          ["Связанные записи", item.related_count],
        ]) + `<section><h3>Доказательства</h3><pre>${escape(JSON.stringify(item.evidence, null, 2))}</pre></section>` +
          this.links(item.record_ids.map((recordId) => {
            const kind = recordId.split("_")[0];
            return ["device", "scenario"].includes(kind) ? this.itemLink(kind, recordId, recordId) : escape(recordId);
          }), "Связанные записи не указаны.");
      }
      if (!dialog.open) dialog.showModal();
    } catch (error) {
      this.error(error);
    }
  }

  async collect(operation, data, revision) {
    const records = [];
    let offset = 0;
    do {
      const response = await this.request(operation, { ...data, offset, limit: EXPORT_PAGE_SIZE, revision });
      records.push(...response.items);
      offset = response.next_offset;
    } while (offset !== null);
    return records;
  }

  async export(format) {
    const button = this.$(format);
    button.disabled = true;
    this.note("Подготовка локальной выгрузки…");
    try {
      const summary = await this.request("inventory_summary");
      const records = await this.collect("list_devices", {}, summary.revision);
      if (format === "csv") {
        const header = DEVICE_COLUMNS.map(([, title]) => csvCell(title)).join(",");
        const lines = records.map((record) => DEVICE_COLUMNS.map(([key]) => csvCell(record[key])).join(","));
        download("yandex-devices.csv", "\ufeff" + [header, ...lines].join("\r\n"), "text/csv;charset=utf-8");
      } else {
        const data = { summary, devices: records };
        for (const collection of ["accounts", "households", "rooms", "providers", "hubs", "groups"]) {
          data[collection] = await this.collect("inventory_summary", { collection }, summary.revision);
        }
        data.scenarios = await this.collect("list_scenarios", { detail: "full" }, summary.revision);
        data.findings = await this.collect("audit", {}, summary.revision);
        download("yandex-inventory.json", JSON.stringify(data, null, 2), "application/json");
      }
      this.note("Выгрузка подготовлена.");
    } catch (error) {
      this.error(error);
    } finally {
      button.disabled = false;
    }
  }

  async refresh() {
    const button = this.$("refresh");
    button.disabled = true;
    this.note("Чтение источников…");
    try {
      const summary = await this.request("refresh_inventory");
      this.summary = summary;
      this.renderSummary();
      const names = { refreshed: "Снимок обновлён", failed: "Источник вернул ошибку", cooldown: ERRORS.cooldown,
        in_progress: "Обновление уже выполняется", authorization_blocked: "Источник ожидает авторизации" };
      this.note(summary.refresh.map(({ result }) => names[result] ?? result).join(" · "));
      this.offset = 0;
      await Promise.all([this.loadPage(), this.loadProviders()]);
    } catch (error) {
      this.error(error);
    } finally {
      button.disabled = false;
    }
  }

  click(event) {
    const button = event.target.closest("button");
    if (!button) return;
    if (button.dataset.tab) this.select(button.dataset.tab);
    if (button.dataset.detail) this.detail(button.dataset.detail, button.dataset.id);
    if (button.id === "json" || button.id === "csv") this.export(button.id);
    if (button.id === "refresh") this.refresh();
    if (button.id === "prev" || button.id === "next") {
      this.offset = button.id === "prev" ? this.offset - PAGE_SIZE : this.result.next_offset;
      this.loadPage();
    }
    if (button.id === "tree" || button.id === "table") {
      this.mode = button.id;
      this.$("table").setAttribute("aria-pressed", String(this.mode === "table"));
      this.$("tree").setAttribute("aria-pressed", String(this.mode === "tree"));
      if (this.result) this.renderPage();
    }
  }
}

if (!customElements.get("yandex-smart-home-manager")) {
  customElements.define("yandex-smart-home-manager", InventoryPanel);
}
