// A person's mouse, keyboard and touch for the browser they took over
// (browser_view.js).  Everything is sent on as it happens and kept nowhere.

const MOVE_MS = 50;
const TAP_PX = 8;
const DOUBLE_MS = 400;
const MAX_ZOOM = 5;
// Kept in the text field: a phone keyboard reports Backspace only if there is
// something to delete.
const FILLER = "\u200b\u200b";

/** Where a point on the screen is on the page, or null beside the picture. */
export function pagePoint(rect, size, clientX, clientY) {
  if (!size || !(rect.width > 0) || !(rect.height > 0)) return null;
  const x = ((clientX - rect.left) / rect.width) * size.width;
  const y = ((clientY - rect.top) / rect.height) * size.height;
  if (x < 0 || y < 0 || x > size.width || y > size.height) return null;
  return { x: Math.round(x), y: Math.round(y) };
}

/** Alt 1, Ctrl 2, Meta 4, Shift 8.  Cmd on a Mac is Ctrl for the browser. */
export function modifiers(e, mac) {
  const ctrl = e.ctrlKey || (mac && e.metaKey);
  return (
    (e.altKey ? 1 : 0) |
    (ctrl ? 2 : 0) |
    (!mac && e.metaKey ? 4 : 0) |
    (e.shiftKey ? 8 : 0)
  );
}

/**
 * What to do with a key press: a key to send, or null when the text field
 * should have it (letters, composing, pasting).
 */
export function keyToSend(e, mac) {
  if (e.isComposing || e.keyCode === 229) return null;
  const mods = modifiers(e, mac);
  if (e.key.length === 1) {
    if (!(mods & 6)) return null; // plain text, or a character made with Alt
    if (e.ctrlKey && e.altKey) return null; // AltGr
    if (e.key.toLowerCase() === "v") return null; // the paste event follows
  } else if (!/^[A-Z][A-Za-z0-9]+$/.test(e.key)) {
    return null;
  } else if (
    ["Shift", "Control", "Alt", "Meta", "Process", "Dead", "Unidentified"].includes(
      e.key,
    )
  ) {
    return null;
  }
  return { key: e.key, code: e.code || "", mods };
}

export class BrowserInput {
  /**
   * @param {object} on
   *   stage: scrolls the enlarged picture; frame: is enlarged; canvas: the
   *   picture; size(): the page's size; send(message); leave(): Shift+Escape.
   */
  constructor(on) {
    this.on = on;
    this.mac = /Mac|iPhone|iPad/.test(navigator.platform || "");
    this.active = false;
    this.zoom = 1;
    this.touches = new Map();
    this.pinch = null;
    this.wheel = null;
    this.lastMove = 0;
    this.lastDown = { at: 0, x: 0, y: 0, clicks: 0 };

    const field = document.createElement("textarea");
    field.className = "browser-field";
    field.setAttribute("aria-label", "Type into the page");
    for (const [name, value] of Object.entries({
      autocomplete: "off",
      autocorrect: "off",
      autocapitalize: "off",
      spellcheck: "false",
      rows: "1",
    }))
      field.setAttribute(name, value);
    this.field = field;
    this.resetField();
    this.listenKeys();
    this.listenPointer();
  }

  setActive(active) {
    if (active === this.active) return;
    this.active = active;
    this.touches.clear();
    this.pinch = null;
    this.field.hidden = !active;
    if (!active) {
      this.setZoom(1);
      this.resetField();
      this.field.blur();
    }
  }

  // -- keyboard ---------------------------------------------------------------

  resetField() {
    this.field.value = FILLER;
    this.field.setSelectionRange(FILLER.length, FILLER.length);
  }

  text(text) {
    const clean = (text || "").replaceAll("\u200b", "");
    if (this.active && clean) this.on.send({ type: "text", text: clean });
  }

  key(key, code, mods) {
    if (!this.active) return;
    this.on.send({ type: "key", event: "down", key, code, mods });
    this.on.send({ type: "key", event: "up", key, code, mods });
  }

  listenKeys() {
    const field = this.field;
    field.addEventListener("keydown", (e) => {
      e.stopPropagation(); // pebble's own shortcuts are off while typing here
      if (e.key === "Escape" && e.shiftKey) {
        e.preventDefault();
        this.on.leave();
        return;
      }
      const press = keyToSend(e, this.mac);
      if (!press) return;
      e.preventDefault();
      this.key(press.key, press.code, press.mods);
    });
    field.addEventListener("beforeinput", (e) => {
      if (e.isComposing || e.inputType === "insertCompositionText") return;
      if (e.inputType.startsWith("delete")) {
        e.preventDefault();
        this.key("Backspace", "Backspace", 0);
      } else if (/^insert(LineBreak|Paragraph)$/.test(e.inputType)) {
        e.preventDefault();
        this.key("Enter", "Enter", 0);
      }
    });
    // Everything else arrives as text: typing, suggestions, dictation, paste.
    const flush = () => {
      this.text(field.value);
      this.resetField();
    };
    field.addEventListener("input", (e) => {
      if (!e.isComposing) flush();
    });
    field.addEventListener("compositionend", () => setTimeout(flush, 0));
  }

  // -- pointer ----------------------------------------------------------------

  point(e) {
    return pagePoint(
      this.on.canvas.getBoundingClientRect(),
      this.on.size(),
      e.clientX,
      e.clientY,
    );
  }

  mouse(event, at, extra) {
    this.on.send({ type: "mouse", event, x: at.x, y: at.y, ...extra });
  }

  clicksAt(at) {
    const last = this.lastDown;
    const again =
      Date.now() - last.at < DOUBLE_MS &&
      Math.hypot(at.x - last.x, at.y - last.y) < 12;
    const clicks = again ? (last.clicks % 3) + 1 : 1;
    this.lastDown = { at: Date.now(), x: at.x, y: at.y, clicks };
    return clicks;
  }

  // Wheel steps are added up and sent every MOVE_MS.
  scroll(at, dx, dy) {
    if (this.wheel) {
      this.wheel.dx += dx;
      this.wheel.dy += dy;
      return;
    }
    this.wheel = { dx, dy };
    setTimeout(() => {
      const sum = this.wheel;
      this.wheel = null;
      if (this.active) this.mouse("wheel", at, sum);
    }, MOVE_MS);
  }

  listenPointer() {
    const { stage } = this.on;
    const listen = (name, handler) =>
      stage.addEventListener(
        name,
        (e) => {
          if (!this.active) return;
          e.preventDefault();
          handler(e);
        },
        { passive: false },
      );
    listen("contextmenu", () => {});
    listen("wheel", (e) => {
      const at = this.point(e);
      const unit = e.deltaMode === 1 ? 20 : 1;
      if (at) this.scroll(at, e.deltaX * unit, e.deltaY * unit);
    });
    listen("pointerdown", (e) => {
      if (stage.setPointerCapture) stage.setPointerCapture(e.pointerId);
      if (e.pointerType === "touch") {
        this.touchDown(e);
        return;
      }
      this.field.focus({ preventScroll: true });
      const at = this.point(e);
      if (!at) return;
      const button = ["left", "middle", "right"][e.button] || "left";
      this.mouse("down", at, {
        button,
        clicks: this.clicksAt(at),
        mods: modifiers(e, this.mac),
      });
    });
    listen("pointermove", (e) => {
      if (e.pointerType === "touch") {
        this.touchMove(e);
        return;
      }
      if (Date.now() - this.lastMove < MOVE_MS) return;
      this.lastMove = Date.now();
      const at = this.point(e);
      if (at) this.mouse("move", at);
    });
    listen("pointerup", (e) => {
      if (e.pointerType === "touch") {
        this.touchUp(e);
        return;
      }
      const at = this.point(e);
      if (!at) return;
      const button = ["left", "middle", "right"][e.button] || "left";
      this.mouse("up", at, { button, clicks: this.lastDown.clicks || 1 });
    });
    listen("pointercancel", (e) => this.touches.delete(e.pointerId));
  }

  // One finger taps and scrolls the page; two enlarge and move the picture.
  touchDown(e) {
    this.touches.set(e.pointerId, {
      x: e.clientX,
      y: e.clientY,
      startX: e.clientX,
      startY: e.clientY,
      moved: false,
    });
    if (this.touches.size === 2) this.pinch = this.span();
  }

  span() {
    const [a, b] = [...this.touches.values()];
    a.moved = b.moved = true; // neither is a tap any more
    return {
      distance: Math.hypot(a.x - b.x, a.y - b.y) || 1,
      x: (a.x + b.x) / 2,
      y: (a.y + b.y) / 2,
    };
  }

  touchMove(e) {
    const touch = this.touches.get(e.pointerId);
    if (!touch) return;
    const dx = touch.x - e.clientX;
    const dy = touch.y - e.clientY;
    if (
      !touch.moved &&
      Math.hypot(e.clientX - touch.startX, e.clientY - touch.startY) < TAP_PX
    )
      return;
    touch.moved = true;
    touch.x = e.clientX;
    touch.y = e.clientY;
    if (this.touches.size === 1) {
      const at = this.point(e);
      const scale =
        this.on.size().width / this.on.canvas.getBoundingClientRect().width;
      if (at) this.scroll(at, dx * scale, dy * scale);
    } else if (this.touches.size === 2 && this.pinch) {
      const now = this.span();
      const { stage } = this.on;
      this.setZoom(
        this.zoom * (now.distance / this.pinch.distance),
        now.x,
        now.y,
      );
      stage.scrollLeft += this.pinch.x - now.x;
      stage.scrollTop += this.pinch.y - now.y;
      this.pinch = now;
    }
  }

  touchUp(e) {
    const touch = this.touches.get(e.pointerId);
    this.touches.delete(e.pointerId);
    this.pinch = null;
    if (!touch || touch.moved) return;
    const at = this.point(e);
    if (!at) return;
    const press = { button: "left", clicks: this.clicksAt(at) };
    this.mouse("move", at);
    this.mouse("down", at, press);
    this.mouse("up", at, press);
  }

  /** Enlarge the picture, keeping what is under (clientX, clientY) there. */
  setZoom(zoom, clientX, clientY) {
    const next = Math.min(MAX_ZOOM, Math.max(1, zoom));
    const { stage, frame } = this.on;
    const box = stage.getBoundingClientRect();
    const x = clientX == null ? 0 : clientX - box.left;
    const y = clientY == null ? 0 : clientY - box.top;
    const factor = next / this.zoom;
    const left = (stage.scrollLeft + x) * factor - x;
    const top = (stage.scrollTop + y) * factor - y;
    this.zoom = next;
    frame.style.width = next * 100 + "%";
    stage.scrollLeft = left;
    stage.scrollTop = top;
  }
}
