export function improvePalaceRemote(Base, rooms, bluetoothApp) {
  const menuLabel = "Меню (HID)";
  const menuHint = "Реакция зависит от экрана и приложения ТВ";
  const screenPermission = "PiPup не получил разрешение на выключение экрана. Разрешите его на телевизоре.";

  return class PalaceRemoteHardware extends Base {
    draw() {
      super.draw();
      const dialog = this.ytDialog;
      const heading = dialog?.querySelector(".d-head");
      if (!heading) return;
      dialog.addEventListener("close", () => {
        if (!dialog.open) this.auroraPreviewObserver?.disconnect();
      });

      const back = document.createElement("button");
      back.type = "button";
      back.className = "aurora-remote-back";
      back.textContent = "Пульт";
      back.hidden = true;
      back.onclick = () => {
        if (!dialog.open || this.subpage === "remote") return;
        this.subpage = "remote";
        this.renderVideo();
        dialog.scrollTop = 0;
        const control = this.modal.querySelector(".tv12ok:not(:disabled)") || heading.querySelector("h2");
        if (control?.matches("h2")) control.tabIndex = -1;
        control?.focus({preventScroll: true});
      };
      heading.insertBefore(back, heading.querySelector("button[aria-label]"));
      this.auroraRemoteBack = back;

      const style = document.createElement("style");
      style.textContent = `
        .yt-preview button:has(> .tv4flash) {
          position: relative;
          overflow: hidden;
        }
        .yt-preview .tv14remote .tv12dpad button {
          -webkit-tap-highlight-color: transparent;
          border-radius: 50% !important;
          outline: none;
        }
        .yt-preview .tv14remote .tv12dpad button:focus-visible {
          outline: 2px solid #765124;
          outline-offset: 2px;
        }
        .yt-preview .tv14remote .tv12dpad button:active {
          box-shadow: inset 0 0 0 2px #946223, inset 0 0 9px #94622377;
        }
        .yt-preview .tv14remote .tv12dpad button :is(ha-icon, svg) {
          pointer-events: none;
          -webkit-tap-highlight-color: transparent;
        }
        dialog.yt-preview[open] {
          --aurora-dialog-left: max(12px, var(--safe-area-inset-left, env(safe-area-inset-left)));
          --aurora-dialog-right: max(12px, var(--safe-area-inset-right, env(safe-area-inset-right)));
          --aurora-dialog-bottom: max(14px, var(--safe-area-inset-bottom, env(safe-area-inset-bottom)));
          box-sizing: border-box !important;
          left: var(--aurora-dialog-left) !important;
          right: var(--aurora-dialog-right) !important;
          max-inline-size: calc(100% - var(--aurora-dialog-left) - var(--aurora-dialog-right)) !important;
          padding-block-end: var(--aurora-dialog-bottom);
          scroll-padding-block-start: 54px;
          scroll-padding-block-end: var(--aurora-dialog-bottom);
        }
        .yt-preview :is(.yt-modal-body, .tv3row, .tv3screen, .tv3apps, .tv11now) {
          min-inline-size: 0;
          max-inline-size: 100%;
          box-sizing: border-box;
        }
        .yt-preview .tv3screen {
          inline-size: 100%;
          aspect-ratio: 16 / 9;
          min-height: 0 !important;
          border: 0 !important;
          box-shadow: inset 0 0 0 1px #d9b97b88;
          overflow: hidden;
        }
        .yt-preview .tv3screen :is(iframe, img) {
          display: block;
          position: absolute;
          inset: 0;
          inline-size: 100%;
          block-size: 100%;
          min-height: 0 !important;
          min-inline-size: 0 !important;
          max-inline-size: 100%;
          border: 0;
        }
        .yt-preview .tv3screen img { object-fit: contain; }
        /* Keep the embedded player viewport at least 200px high, including
           on narrow screens. Scale the whole frame to fit its 16:9 slot. */
        .yt-preview .tv3screen iframe {
          inset: 0 auto auto 0;
          inline-size: max(100%, 360px);
          block-size: auto;
          max-inline-size: none;
          aspect-ratio: 16 / 9;
          transform-origin: top left;
          transform: scale(var(--aurora-preview-scale, 1));
        }
        .yt-preview .tv3row button {
          min-inline-size: 0;
          overflow-wrap: anywhere;
        }
        .yt-preview .d-head {
          background: linear-gradient(108deg, #ffefdb, #f4e5d0 68%, #e4ceb0) !important;
        }
        .yt-preview .d-head .aurora-remote-back:not([hidden]) {
          width: auto;
          min-width: 52px;
          min-height: 36px;
          height: auto;
          padding: 4px 9px;
          margin-inline-start: auto;
          font-size: 12px;
          flex: none;
          line-height: 1.2;
        }
        .yt-preview .d-head .aurora-remote-back[hidden] { display: none !important; }
        .yt-preview .aurora-preview-power {
          display: inline-flex;
          align-items: center;
          justify-content: center;
          gap: 4px;
          min-inline-size: 0;
        }
        .yt-preview .aurora-preview-power ha-icon { --mdc-icon-size: 16px; }
      `;
      this.shadowRoot.append(style);
    }

    renderVideo(...args) {
      super.renderVideo(...args);
      this.auroraPreviewObserver?.disconnect();
      if (this.auroraRemoteBack) this.auroraRemoteBack.hidden = this.subpage === "remote";
      if (this.subpage === "remote") {
        const screen = this.modal?.querySelector(".tv14remote .tv14-row")?.children[1];
        if (screen) screen.onclick = () => this.auroraToggleScreen();
      } else if (!this.subpage) {
        this.auroraDecoratePreviewPower();
        const preview = this.modal?.querySelector(".tv3screen");
        if (preview) {
          this.auroraPreviewObserver ??= new ResizeObserver(entries => {
            for (const {target, contentRect} of entries) {
              target.style.setProperty("--aurora-preview-scale", Math.min(1, contentRect.width / 360));
            }
          });
          this.auroraPreviewObserver.observe(preview);
        }
      }
    }

    disconnectedCallback() {
      this.auroraPreviewObserver?.disconnect();
      super.disconnectedCallback?.();
    }

    p14Paint() {
      const view = this.p14State().view;
      if (view?.wrap?.isConnected && view.keys) {
        view.openAuroraDiagnostics = () => this.auroraOpenBluetooth();
        const menu = view.keys.find(item => item.key === "menu");
        if (menu) {
          menu.label = menuLabel;
          const label = menu.button.querySelector(".tv14-label");
          if (label?.textContent !== menuLabel && label) label.textContent = menuLabel;
          if (menu.button.getAttribute("aria-label") !== menuLabel) menu.button.setAttribute("aria-label", menuLabel);
          if (menu.button.getAttribute("aria-description") !== menuHint) menu.button.setAttribute("aria-description", menuHint);
        }
      }
      super.p14Paint();
    }

    async p14Key(key) {
      const state = this.p14State();
      const menu = key === "menu" && this.auroraHidAllowed && this.p14Active() &&
        !state.busy && state.status?.ready_keys.includes(key) ? this.remoteSession : null;
      await super.p14Key(key);
      if (menu?.feedback === "Команда отправлена") {
        this.auroraRemoteFeedback(menu, "Команда «Меню» отправлена. Проверьте реакцию на ТВ.");
      }
    }

    auroraDecoratePreviewPower() {
      // The original preview power button carries the click handler. Update
      // its label and icon in place, without rerouting power commands.
      const buttons = this.modal?.querySelectorAll(".tv3row button") || [];
      const power = [...buttons].find(button => button.classList.contains("aurora-preview-power") ||
        /^(?:[⏻�]\s*)+(?:Вкл|Выкл)\.$/u.test(button.textContent.trim()));
      if (!power || power.classList.contains("aurora-preview-power")) return;
      const turnOn = /Вкл\.$/u.test(power.textContent.trim());
      power.classList.add("aurora-preview-power");
      power.setAttribute("aria-label", turnOn ? "Включить ТВ" : "Выключить ТВ");
      const icon = document.createElement("ha-icon");
      icon.setAttribute("icon", "mdi:power");
      icon.setAttribute("aria-hidden", "true");
      const text = document.createElement("span");
      text.textContent = turnOn ? "Вкл." : "Выкл.";
      power.replaceChildren(icon, text);
    }

    auroraRemoteFeedback(session, message) {
      if (!session || this.remoteSession !== session || !this.activeRemoteWrap()) return;
      session.feedback = message;
      const status = this.activeRemoteWrap().querySelector(".tv14-feedback");
      if (status && status.textContent !== message) status.textContent = message;
    }

    async auroraToggleScreen() {
      const session = this.remoteSession;
      if (!this.allow || !session || !this.activeRemoteWrap() || this.auroraScreenPending) return;
      const entityId = rooms[this.selectedRoom || 0]?.screen;
      const screen = this._h?.states?.[entityId];
      const reply = message => this.auroraRemoteFeedback(session, message);
      if (!screen || !["on", "off"].includes(screen.state)) {
        reply("Управление экраном ТВ сейчас недоступно.");
        return;
      }
      const turningOff = screen.state === "on";
      const canSleep = screen.attributes?.can_sleep;
      if (turningOff && (canSleep === false || (typeof canSleep !== "boolean" && screen.attributes?.sleep_method === null))) {
        reply(screenPermission);
        return;
      }

      this.auroraScreenPending = true;
      reply("Отправка команды экрана…");
      try {
        // Ask the frontend to suppress its global error toast. The error is
        // still rejected and is shown alongside the affected controls.
        await this._h.callService("switch", turningOff ? "turn_off" : "turn_on", {}, {entity_id: entityId}, false);
        reply("Команда экрана отправлена.");
      } catch (error) {
        const missingPermission = turningOff && /no granted way to switch its screen off/i.test(error?.message || "");
        reply(missingPermission ? screenPermission : "Команда экрана не подтверждена. Проверьте состояние ТВ.");
      } finally {
        this.auroraScreenPending = false;
      }
    }

    async auroraOpenBluetooth() {
      const session = this.remoteSession;
      const userId = this._h?.user?.id;
      const currentAdmin = () => this.allow && this.p14Active() && session && this.remoteSession === session &&
        this._h?.user?.is_admin === true && this._h.user.id === userId;
      if (!currentAdmin() || this.auroraBluetoothPending) return;
      this.auroraBluetoothPending = true;
      const unavailable = "Панель Bluetooth недоступна. Проверьте запуск приложения в настройках Home Assistant.";
      try {
        const panel = this._h.panels?.app;
        if (panel?.component_name !== "app" || panel.url_path !== "app") throw new Error();
        const info = await this._h.callWS({type: "supervisor/ingress/info", slug: bluetoothApp});
        if (info?.state !== "started" || (info.slug && info.slug !== bluetoothApp) ||
            typeof info.ingress_url !== "string" || !info.ingress_url.startsWith("/api/hassio_ingress/")) {
          throw new Error();
        }
        if (currentAdmin()) {
          // The registered HA panel opens its own Ingress session. Never
          // navigate directly to the URL from the preflight response.
          this.auroraNavigateToApp("/app/" + encodeURIComponent(bluetoothApp));
        }
      } catch {
        if (currentAdmin()) this.auroraRemoteFeedback(session, unavailable);
      } finally {
        this.auroraBluetoothPending = false;
      }
    }

    auroraNavigateToApp(path) {
      window.location.assign(path);
    }
  };
}
