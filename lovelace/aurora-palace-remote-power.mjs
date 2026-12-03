export function addPalacePower(Base) {
  const domain = "aurora_bt_remote";
  const service = "set_power";
  const labels = {on: "Включить ТВ", off: "Выключить ТВ"};

  return class PalaceRemotePower extends Base {
    draw() {
      super.draw();
      if (!this.ytDialog) return;
      this.ytDialog.addEventListener("close", () => { this.auroraPowerView = null; });
      const style = document.createElement("style");
      style.textContent = `
        .yt-preview .aurora-local-power {
          display: grid;
          grid-template-columns: repeat(2, minmax(0, 1fr));
          gap: 5px;
          min-inline-size: 0;
          flex: 2 1 0;
        }
        .yt-preview .tv14-row:has(> .aurora-local-power) {
          grid-template-columns: minmax(0, 2fr) repeat(2, minmax(0, 1fr));
        }
        .yt-preview .tv14-row:has(> .aurora-local-power):has(> button[hidden]) {
          grid-template-columns: minmax(0, 2fr) minmax(0, 1fr);
        }
        .yt-preview .aurora-local-power button {
          min-inline-size: 0;
          min-block-size: 44px;
          overflow-wrap: anywhere;
          padding-inline: 3px;
        }
        .yt-preview .aurora-local-power button[aria-disabled="true"] { opacity: .48; cursor: default; }
        .yt-preview .aurora-local-power button ha-icon { --mdc-icon-size: 14px; }
        .yt-preview .aurora-local-power-status {
          min-block-size: 3.9em;
          margin: 0;
          color: var(--p14-ink, #543a24);
          font: 11px/1.3 system-ui;
          overflow-wrap: anywhere;
        }
      `;
      this.shadowRoot.append(style);
    }

    refresh() {
      super.refresh();
      this.auroraPaintPower();
    }

    auroraPowerKind() {
      if (this.selectedRoom) return null;
      if (this.subpage === "remote") return "remote";
      return this.subpage ? null : "preview";
    }

    renderVideo(...args) {
      const previous = this.auroraPowerView;
      const focused = this.shadowRoot.activeElement?.dataset.auroraPowerState;
      super.renderVideo(...args);
      const kind = this.auroraPowerKind();
      if (!kind || !this.modal) {
        this.auroraPowerView = null;
        return;
      }
      const view = this.ytDialog?.open && previous?.kind === kind ? previous : {kind};
      this.auroraPowerView = view;
      if (!view.group?.isConnected) {
        const remote = kind === "remote";
        const row = remote ? this.modal.querySelector(".tv14remote > .tv14-row") : null;
        const legacy = remote ? row?.firstElementChild : this.modal.querySelector(".tv3row > .aurora-preview-power");
        if (!legacy?.matches("button")) return;
        this.auroraMountPower(view, legacy);
      }
      this.auroraPaintPower();
      if (view === previous && focused && this.shadowRoot.activeElement !== view.buttons[focused]) {
        view.buttons[focused]?.focus({preventScroll: true});
      }
    }

    auroraMountPower(view, legacy) {
      const group = document.createElement("div");
      group.className = "aurora-local-power";
      group.setAttribute("role", "group");
      group.setAttribute("aria-label", "Питание ТВ");
      const status = document.createElement("p");
      status.id = "aurora-local-power-status";
      status.className = "aurora-local-power-status";
      status.setAttribute("role", "status");

      const buttons = {};
      for (const [state, label] of Object.entries(labels)) {
        const button = document.createElement("button");
        button.type = "button";
        button.className = view.kind === "remote" ? "tv14-button" : "aurora-preview-power";
        button.dataset.auroraPowerState = state;
        button.setAttribute("aria-label", label);
        button.setAttribute("aria-describedby", status.id);
        const icon = document.createElement("ha-icon");
        icon.setAttribute("icon", state === "on" ? "mdi:power-on" : "mdi:power");
        icon.setAttribute("aria-hidden", "true");
        const caption = document.createElement("span");
        caption.textContent = label;
        button.append(icon, caption);
        button.onclick = () => this.auroraSetPower(view, state, button);
        group.append(button);
        buttons[state] = button;
      }
      const row = legacy.parentElement;
      legacy.onclick = null;
      legacy.replaceWith(group);
      row.after(status);
      Object.assign(view, {group, status, buttons});
    }

    auroraPowerStatus(view) {
      const hass = this._h;
      const attrs = hass?.states?.[this.auroraHidEntity]?.attributes;
      const state = attrs?.power_state;
      const ready = this.allow && view.userId && hass?.user?.id === view.userId &&
        hass.services?.[domain]?.[service] && typeof attrs?.power_pending === "boolean";
      const waiting = Boolean(this.auroraPowerRequest || (ready && attrs.power_pending));
      // A service reply can precede the independent HA state subscription.
      const result = view.feedback;
      const settling = result?.target && state !== result.target && state === result.reported;
      return {
        waiting,
        ready,
        state,
        on: Boolean(ready && !waiting && !settling && state === "off" && attrs.power_on_available === true),
        off: Boolean(ready && !waiting && !settling && state === "on" && attrs.power_off_available === true),
      };
    }

    auroraPaintPower() {
      const view = this.auroraPowerView;
      if (!view?.group?.isConnected) return;
      const userId = this._h?.user?.id;
      if (view.userId !== userId) {
        view.userId = userId;
        view.feedback = null;
      }
      const power = this.auroraPowerStatus(view);
      if (view.feedback?.target) {
        if (power.state === view.feedback.target) view.feedback.reported = power.state;
        else if (power.state !== view.feedback.reported) view.feedback = null;
      }
      for (const state of Object.keys(labels)) {
        const disabled = String(!power[state]);
        const button = view.buttons[state];
        if (button.getAttribute("aria-disabled") !== disabled) button.setAttribute("aria-disabled", disabled);
      }
      let message;
      if (power.waiting) message = "Ожидается подтверждение состояния ТВ…";
      else if (!power.ready) message = "Локальное управление питанием ТВ недоступно.";
      else if (power.state === "on") message = "ТВ включён.";
      else if (power.state === "off") message = "ТВ выключен.";
      else message = "Состояние питания ТВ неизвестно.";
      if (!power.waiting && power.ready && ["on", "off"].includes(power.state) && !power.on && !power.off) {
        message += " Изменение питания сейчас недоступно.";
      }
      if (view.feedback && !power.waiting) {
        message = view.feedback.failed ? `${view.feedback.message} ${message}` : view.feedback.message;
      }
      if (power.waiting && view.feedback?.failed) message = `${view.feedback.message} Повторное действие пока недоступно.`;
      if (view.status.textContent !== message) view.status.textContent = message;
    }

    async auroraSetPower(view, state, button) {
      const userId = view.userId;
      const currentView = () => this.auroraPowerView === view && this.ytDialog?.open &&
        view.kind === this.auroraPowerKind() && this._h?.user?.id === userId;
      if (!currentView() || !button.isConnected || view.buttons[state] !== button || !this.auroraPowerStatus(view)[state]) return;

      this.auroraPowerRequest = true;
      view.feedback = null;
      this.auroraPaintPower();
      try {
        await this._h.callService(domain, service, {state}, undefined, false);
        if (currentView()) {
          view.feedback = {
            message: state === "on" ? "Включение ТВ подтверждено." : "Выключение ТВ подтверждено.",
            target: state,
            reported: this.auroraPowerStatus(view).state,
          };
        }
      } catch {
        if (currentView()) view.feedback = {message: "Действие не подтверждено. Проверьте состояние ТВ.", failed: true};
      } finally {
        this.auroraPowerRequest = false;
        this.auroraPaintPower();
      }
    }
  };
}
