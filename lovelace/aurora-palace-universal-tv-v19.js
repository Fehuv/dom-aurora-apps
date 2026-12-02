customElements.whenDefined('aurora-palace-universal-tv-v18').then(()=>{
const Base=customElements.get('aurora-palace-universal-tv-v18');
if(customElements.get('aurora-palace-universal-tv-v19'))return;
const DOMAIN = "aurora_bt_remote";
const SERVICE = "send_key";
const DEFAULT_REMOTE = "remote.aurora_kitchen_tv";
const KEYS = new Set(["up", "down", "left", "right", "ok", "home", "back", "menu",
  "mute", "play_pause", "next", "previous", "volume_up", "volume_down"]);
const VOLUME_STEPS = new Map([["volume_up", "volume_step_up"], ["volume_down", "volume_step_down"]]);

class PalaceTV19 extends Base {
  setConfig(config) {
    super.setConfig(config);
    this.auroraHidEntity = config.hid_remote_entity || DEFAULT_REMOTE;
    this.auroraHidAllowed = config.allow_commands === true;
  }

  p14Poll() {
    const state = this.p14State();
    if (!this.p14Active() || state.busy) return;
    state.last = Date.now();
    const hass = this._h;
    const entity = hass?.states?.[this.auroraHidEntity];
    const available = hass?.services?.[DOMAIN]?.[SERVICE] &&
      (entity?.state === "on" || entity?.state === "off");
    if (!available) {
      state.status = null;
      state.error = "сервис управления недоступен";
    } else {
      const reported = entity.attributes?.ready_keys;
      const keys = Array.isArray(reported) ? reported.filter(key => KEYS.has(key)) : [];
      const readyKeys = keys.filter(key => !VOLUME_STEPS.has(key));
      if (entity.attributes?.volume_step_available === true) readyKeys.push(...VOLUME_STEPS.keys());
      state.status = {ready_keys: readyKeys, hid_ready: keys.length > 0};
      state.error = "";
    }
    this.p14Paint();
  }

  async p14Fetch(path, data) {
    if (path !== "key" || !KEYS.has(data?.key) || !this.auroraHidAllowed ||
        !this._h?.services?.[DOMAIN]?.[SERVICE]) {
      throw new Error("Команда пульта недоступна");
    }
    await this._h.callService(DOMAIN, SERVICE, {command: VOLUME_STEPS.get(data.key) || data.key});
  }

  async p14Key(key) {
    const state = this.p14State();
    if (!this.auroraHidAllowed || !this.p14Active() || state.busy || !state.status?.ready_keys.includes(key)) return;
    state.busy = true;
    this.p14Paint();
    try {
      await this.p14Fetch("key", {key});
      if (state.view?.feedback) state.view.feedback.textContent = "Команда отправлена";
    } catch {
      if (state.view?.feedback) state.view.feedback.textContent = "Команду не удалось выполнить";
    } finally {
      state.busy = false;
      this.p14Poll();
      this.p14Paint();
    }
  }

  p14Paint() {
    const state = this.p14State();
    const view = state.view;
    if (!view?.wrap?.isConnected) return;
    for (const item of view.keys) item.fallback = null;
    super.p14Paint();
    for (const item of view.keys) {
      const ready = state.status?.ready_keys.includes(item.key) === true;
      item.button.disabled = !this.auroraHidAllowed || state.busy || !ready;
      if (VOLUME_STEPS.has(item.key) && ready) {
        item.button.title = item.label + " · шаг 1%";
      }
    }

    if (state.status && !state.status.hid_ready) {
      view.hid.dataset.ready = "false";
      view.hid.textContent = "Bluetooth HID · нет активных клавиш";
    }
    const admin = this.allow && this._h?.user?.is_admin === true;
    const diagnostic = view.wrap.querySelector(".tv14-row")?.children[2];
    view.openAuroraDiagnostics ??= view.setup.onclick;
    for (const button of [view.setup, diagnostic]) {
      if (!button) continue;
      button.hidden = !admin || (button === view.setup && Boolean(state.status?.hid_ready));
      button.disabled = !admin;
      button.onclick = admin ? () => {
        if (this.allow && this._h?.user?.is_admin === true) view.openAuroraDiagnostics?.();
      } : null;
      if (button.hidden) button.style.setProperty("display", "none", "important");
      else button.style.removeProperty("display");
    }
  }

draw(){super.draw();const style=document.createElement('style');style.textContent=`
dialog.yt-preview[open]{display:block!important;height:auto!important;min-height:0!important;max-height:calc(100vh - 48px)!important;max-height:calc(100dvh - 48px)!important;overflow-y:auto!important;overflow-x:hidden!important;box-sizing:border-box!important;-webkit-overflow-scrolling:touch}
dialog.yt-preview[open] .yt-modal-body{display:block!important;flex:none!important;height:auto!important;max-height:none!important;min-height:0!important;overflow:visible!important}
dialog.yt-preview[open] .d-head{position:sticky!important;top:0!important;z-index:5!important;flex:none!important}
`;this.shadowRoot.append(style);}
}
customElements.define('aurora-palace-universal-tv-v19',PalaceTV19);
});
