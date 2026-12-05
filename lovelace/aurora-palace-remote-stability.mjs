export function stabilizePalaceRemote(Base, rooms) {
  const roomNumber = card => card.selectedRoom || 0;
  const mode = entity => {
    const state = entity?.state;
    return ["off", "unknown", "unavailable"].includes(state) ? state : state ? "online" : null;
  };
  const switchMode = entity => entity?.state === "on" ? "on" : mode(entity);
  const features = entity => Number(entity?.attributes?.supported_features) || 0;
  const controlMode = entity => [entity?.entity_id, mode(entity), features(entity)];
  const setText = (element, value) => {
    if (element && element.textContent !== value) element.textContent = value;
  };
  const buttonLabel = button => button.getAttribute("aria-label") || button.textContent.trim();

  return class StablePalaceRemote extends Base {
    draw() {
      super.draw();
      const style = document.createElement("style");
      // Reserve the media lines even for a short title or an empty time.
      // This keeps a focused/pressed button under the same pointer.
      style.textContent = `
        .tv14remote .tv14-now strong {
          line-height: 1.25 !important;
          block-size: 2.5em;
          display: -webkit-box !important;
          -webkit-line-clamp: 2;
          -webkit-box-orient: vertical;
          overflow: hidden;
        }
        .tv14remote .tv14-now .tv14-time {
          display: block;
          min-block-size: 1.25em;
        }
        .tv14remote .tv14-feedback { min-block-size: 2.6em; }
        .yt-modal-body:has(.tv14remote) .tv3status span:last-child {
          min-inline-size: 0;
          white-space: nowrap;
          overflow: hidden;
          text-overflow: ellipsis;
        }
      `;
      this.shadowRoot.append(style);
      const dialog = this.ytDialog;
      if (!dialog) return;

      const release = (press, delay) => {
        if (!press || press !== this.remotePress) return;
        clearTimeout(press.timer);
        press.timer = setTimeout(() => {
          if (press !== this.remotePress) return;
          this.remotePress = null;
          if (this.remoteSession === press.session && this.activeRemoteWrap()) this.renderVideo(false);
        }, delay);
      };
      dialog.addEventListener("pointerdown", event => {
        const button = event.composedPath().find(node => node instanceof HTMLButtonElement);
        if (button?.disabled || !this.p14State().view?.keys?.some(item => item.button === button)) return;
        clearTimeout(this.remotePress?.timer);
        this.remotePress = {pointer: event.pointerId, session: this.remoteSession};
        release(this.remotePress, 2000); // Reconcile an abandoned press.
      }, true);
      for (const type of ["pointerup", "pointercancel"]) {
        dialog.addEventListener(type, event => {
          const press = this.remotePress;
          if (press?.pointer === event.pointerId) release(press, type === "pointerup" ? 350 : 0);
        }, true);
      }
      dialog.addEventListener("click", () => release(this.remotePress, 0));
      dialog.addEventListener("close", () => {
        clearTimeout(this.remotePress?.timer);
        this.remotePress = this.remoteSession = null;
      });
    }

    remoteControlModes() {
      const selected = roomNumber(this);
      const states = this._h?.states || {};
      const room = rooms[selected] || {};
      const tv = this.actualTv;
      const media = this.currentMedia.e;
      return JSON.stringify([
        selected, this.allow, ...controlMode(tv), ...controlMode(this.station),
        switchMode(states[room.screen]), switchMode(states[room.remote]),
        selected ? [
          ...controlMode(media), media?.state === "playing",
          typeof tv?.attributes?.volume_level === "number",
          typeof media?.attributes?.volume_level === "number",
        ] : null,
      ]);
    }

    activeRemoteWrap() {
      if (!this.ytDialog?.open || this.subpage !== "remote") return null;
      return this.modal?.querySelector(".tv14remote") || null;
    }

    refresh() {
      super.refresh();
      if (this.activeRemoteWrap()) {
        // Screen and native remote availability can change without changing
        // the media signature that triggers the inherited renderVideo(false).
        this.renderVideo(false);
      }
    }

    showYoutube() {
      super.showYoutube();
      if (this.p14Active()) this.p14Poll();
    }

    renderVideo(...args) {
      const wrap = this.activeRemoteWrap();
      const selected = roomNumber(this);
      const previous = this.remoteView;
      const sameRoom = wrap && previous?.wrap === wrap && previous.room === selected;
      const passive = args[0] === false;
      const pressed = this.remotePress && this.remotePress.session === this.remoteSession;
      if (passive && sameRoom && (pressed || previous.modes === this.remoteControlModes())) {
        const media = this.currentMedia;
        const tv = this.actualTv;
        const state = media.e?.state;
        // Align with updateYoutube in v2, which requests a passive update
        // when this metadata changes.
        this.modalId = [media.kind, media.e?.attributes?.media_content_id, media.title, state, tv?.state].join("|");
        setText(wrap.querySelector(".tv14-now strong"), media.title || "Нет данных о содержимом");
        const app = media.e?.attributes?.app_name || tv?.attributes?.source;
        const playing = ["playing", "paused", "buffering"].includes(state);
        const caption = app ? app + (playing ? state === "paused" ? " · Пауза" : " · Идёт" : " · источник")
          : "Источник не определён";
        setText(this.modal.querySelector(".tv3status span:last-child"), caption);
        if (this.p14Active()) this.p14Poll();
        return;
      }

      // Changes to the actions available on the same TV can change the
      // inherited controls. Preserve the position and focused action.
      const focused = this.shadowRoot.activeElement;
      const label = passive && sameRoom && focused?.matches("button") && wrap.contains(focused)
        ? buttonLabel(focused) : null;
      const focusedRoom = passive && sameRoom && focused?.closest(".modal-tabs") ? focused.dataset.room : null;
      const offset = passive && sameRoom ? this.ytDialog.scrollTop : null;
      super.renderVideo(...args);
      const updated = this.subpage === "remote" ? this.modal?.querySelector(".tv14remote") : null;
      this.remoteView = updated ? {wrap: updated, room: selected, modes: this.remoteControlModes()} : null;
      if (!sameRoom || !updated || !this.remoteSession) this.remoteSession = updated ? {feedback: ""} : null;
      if (updated) {
        const feedback = updated.querySelector(".tv14-feedback");
        feedback?.setAttribute("role", "status");
        setText(feedback, this.remoteSession.feedback);
        const readiness = updated.querySelector(".tv14-hid");
        if (readiness && feedback) readiness.after(feedback);
        this.tickTv();
        if (this.p14Active()) this.p14Poll();
      }

      let candidate;
      if (label && updated) {
        candidate = [...updated.querySelectorAll("button")].find(button => buttonLabel(button) === label);
      } else if (focusedRoom != null) {
        candidate = [...this.modal.querySelectorAll(".modal-tabs button")].find(button => button.dataset.room === focusedRoom);
      }
      if (candidate && !candidate.disabled && !candidate.hidden) candidate.focus({preventScroll: true});
      if (offset !== null) this.ytDialog.scrollTop = offset;
    }

    async p14Key(key) {
      if (!this.auroraHidAllowed || !this.p14Active()) return;
      const state = this.p14State();
      const session = this.remoteSession;
      const reply = message => {
        const view = state.view;
        if (session && this.p14Active() && this.remoteSession === session && view?.wrap?.isConnected) {
          session.feedback = message;
          setText(view.feedback, message);
        }
      };

      if (state.busy) {
        reply("Предыдущая команда ещё выполняется.");
        return;
      }
      this.p14Poll();
      if (!state.status?.ready_keys?.includes(key)) {
        reply("Эта кнопка сейчас недоступна.");
        return;
      }

      state.busy = true;
      reply("Отправка…");
      try {
        await this.p14Fetch("key", {key});
        reply("Команда отправлена");
      } catch {
        reply("Нет подтверждения команды. Проверьте результат на ТВ.");
      } finally {
        state.busy = false;
        if (this.p14Active()) this.p14Poll();
      }
    }
  };
}
