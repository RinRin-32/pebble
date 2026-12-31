"use strict";
/* Settings, Voice: which engine speaks each language, and each engine's voice.
   Everyone sets their own; admins also have a page with the defaults for everyone.
   Changes save at once and are heard from the next sentence.  The server
   resolves the choice in core/speech.py; fallbackEngine mirrors it to say
   what "Default" means. */
(function () {
  const { el, card, note, ask } = window.SettingsUI;
  const LANGUAGES = {
    en: "English",
    ja: "Japanese",
    th: "Thai",
    zh: "Chinese",
    ko: "Korean",
    fr: "French",
    de: "German",
    es: "Spanish",
    it: "Italian",
    pt: "Portuguese",
    nl: "Dutch",
  };
  let state = null;
  let scope = "mine";
  let root = null;
  let saving = Promise.resolve();
  let playing = null;

  function engine(alias) {
    return state.engines.find((e) => e.alias === alias) || null;
  }

  function speaks(e, lang) {
    return !e.languages.length || e.languages.includes(lang);
  }

  function choices() {
    return state[scope];
  }

  // The engine used when this scope makes no choice for the language.
  function fallbackEngine(lang) {
    const wanted = scope === "mine" ? [state.everyone.engines[lang]] : [];
    for (const alias of wanted.concat(state.default_engine)) {
      const e = engine(alias);
      if (e && speaks(e, lang)) return e;
    }
    return state.engines.find((e) => e.languages.includes(lang)) || null;
  }

  function engineFor(lang) {
    const e = engine(choices().engines[lang]);
    return e && speaks(e, lang) ? e : fallbackEngine(lang);
  }

  function voiceOf(alias) {
    return choices().voices[alias] || state.everyone.voices[alias] || "";
  }

  function describeVoice(v) {
    if (!v.pitch) return v.id;
    const tone = v.pitch < 145 ? "deep" : v.pitch < 180 ? "medium" : "high";
    return v.id + " · " + tone;
  }

  function save() {
    const url =
      scope === "mine"
        ? "/v1/api/voice/settings"
        : "/v1/api/admin/voice/settings";
    const body = structuredClone(choices());
    const where = root;
    saving = saving
      .then(() => ask(url, "PUT", body))
      .then(() => showToast("Voice settings saved"))
      .catch(() => {
        showToast("Could not save voice settings", "error");
        if (where === root) loadVoiceSettings(root, scope);
      });
  }

  function choose(part, key, value) {
    if (value) choices()[part][key] = value;
    else delete choices()[part][key];
    save();
    render();
  }

  function play(btn, alias, lang) {
    if (playing) playing.pause();
    // Started inside the tap, or iOS refuses to play once the clip arrives.
    const audio = (playing = new Audio());
    audio.play().catch(() => {});
    btn.disabled = true;
    authFetch("/v1/api/voice/preview", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        engine: alias,
        voice: voiceOf(alias),
        language: lang,
      }),
    })
      .then((r) => {
        if (!r.ok) throw new Error("preview failed");
        return r.blob();
      })
      .then((blob) => {
        if (playing !== audio) return;
        const url = URL.createObjectURL(blob);
        audio.addEventListener("ended", () => URL.revokeObjectURL(url));
        audio.src = url;
        return audio.play();
      })
      .catch(() => showToast("Could not play this voice", "error"))
      .finally(() => {
        btn.disabled = false;
      });
  }

  function voiceControls(label, text, control, alias, lang) {
    control.setAttribute("aria-label", label);
    const listen = window.SettingsUI.button(
      "▶ Listen",
      (b) => play(b, alias, lang),
      { name: label },
    );
    listen.disabled = !alias;
    return window.SettingsUI.row(label, text, [control, listen], true);
  }

  function select(options, value, onChange) {
    const s = el("select");
    for (const [val, text] of options) {
      const o = el("option", "", text);
      o.value = val;
      s.append(o);
    }
    s.value = value;
    if (s.selectedIndex < 0) s.value = "";
    s.addEventListener("change", () => onChange(s.value));
    return s;
  }

  function languageRow(lang) {
    const fallback = fallbackEngine(lang);
    const options = [
      ["", fallback ? "Default (" + fallback.alias + ")" : "None"],
    ];
    for (const e of state.engines)
      if (speaks(e, lang)) options.push([e.alias, e.alias]);
    const used = engineFor(lang);
    const control = select(options, choices().engines[lang] || "", (v) =>
      choose("engines", lang, v),
    );
    control.dataset.language = lang;
    return voiceControls(LANGUAGES[lang] || lang, "", control, used && used.alias, lang);
  }

  function voiceRow(e) {
    const current = choices().voices[e.alias] || "";
    const shared = scope === "mine" ? state.everyone.voices[e.alias] : "";
    let control;
    if (e.voices.length) {
      const options = [["", shared ? "Default (" + shared + ")" : "Default"]];
      for (const v of e.voices) options.push([v.id, describeVoice(v)]);
      control = select(options, current, (v) => choose("voices", e.alias, v));
    } else {
      control = el("input", "set-input");
      control.type = "text";
      control.maxLength = 128;
      control.placeholder = shared || "Default";
      control.value = current;
      control.addEventListener("change", () =>
        choose("voices", e.alias, control.value.trim()),
      );
    }
    control.dataset.engine = e.alias;
    const spoken = e.languages.map((l) => LANGUAGES[l] || l).join(", ");
    const lang = speaks(e, "en") ? "en" : e.languages[0];
    return voiceControls(e.alias, spoken, control, e.alias, lang);
  }

  function render() {
    if (!state.default_engine || !state.engines.length) {
      root.replaceChildren(note("No voice is available to you yet."));
      return;
    }
    const known = new Set(state.engines.flatMap((e) => e.languages));
    // An engine that lists no languages may speak any of them.
    if (state.engines.some((e) => !e.languages.length))
      Object.keys(LANGUAGES).forEach((l) => known.add(l));
    const order = Object.keys(LANGUAGES);
    const langs = [...known].sort(
      (a, b) =>
        (order.indexOf(a) + 1 || 99) - (order.indexOf(b) + 1 || 99) ||
        a.localeCompare(b),
    );
    // Keep the keyboard on the menu that was just used.
    const used = document.activeElement;
    const label = root.contains(used) && used.getAttribute("aria-label");
    root.replaceChildren(
      el("h3", "", "Languages"),
      card(...langs.map(languageRow)),
      note("Which engine speaks each language."),
      el("h3", "", "Voices"),
      card(...state.engines.map(voiceRow)),
      note("The voice each engine uses, in every language it speaks."),
    );
    for (const c of root.querySelectorAll("[aria-label]"))
      if (label && c.getAttribute("aria-label") === label) c.focus();
  }

  function loadVoiceSettings(into, who) {
    root = into;
    scope = who;
    ask("/v1/api/voice/settings")
      .then((data) => {
        if (into !== root) return; // another page was opened meanwhile
        state = data;
        render();
      })
      .catch(() => into.replaceChildren(note("Failed to load voice settings")));
  }

  window.loadVoiceSettings = loadVoiceSettings;
})();
