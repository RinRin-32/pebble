"use strict";
/* Settings, Models: which models there are, what each is used for, and one
   page per model. */
(function () {
  const {
    el,
    card,
    row,
    button,
    link,
    toggle,
    saving,
    note,
    select,
    input,
    line,
    fold,
    wrong,
    pointOut,
    ask,
    holds,
  } = window.SettingsUI;
  const MODELS = "/v1/api/admin/model-definitions";
  const SETTINGS = "/v1/api/admin/settings";
  const NEW = "new";
  const settings = () => window.TS_SHELL.settings;
  const at = (id) => MODELS + "/" + encodeURIComponent(id);

  // name, words, what the server uses when no address is given, an example
  const PROVIDERS = [
    ["openai", "OpenAI", "https://api.openai.com/v1", "gpt-5.5"],
    ["anthropic", "Anthropic", "https://api.anthropic.com", "claude-"],
    [
      "google",
      "Google",
      "https://generativelanguage.googleapis.com/v1beta/openai/",
      "gemini-",
    ],
    ["xai", "xAI", "", "grok-"],
    [
      "openai-compatible",
      "Own server, speaks like OpenAI",
      "http://your-server:8000/v1",
      "GLM5",
    ],
    [
      "anthropic-compatible",
      "Own server, speaks like Anthropic",
      "http://your-server:8000",
      "deepseek-ai/DeepSeek-V4-Flash",
    ],
  ];
  const EFFORTS = [
    ["none", "None"],
    ["minimal", "Minimal"],
    ["low", "Low"],
    ["medium", "Medium"],
    ["high", "High"],
    ["xhigh", "Very high"],
    ["max", "Highest"],
  ];

  // What a model can do.  Only what somebody set here is stored; the rest
  // follows pebble's own list of known models, also when that list grows.
  const ABILITIES = {
    supports_tools: "Use tools",
    supports_vision: "See pictures",
    supports_pdf: "Read PDFs",
    supports_web_search: "Search the web by itself",
    supports_temperature: "Take a temperature",
    supports_effort: "Take a thinking level",
    supports_verbosity: "Take a length of answers",
    supports_pro_mode: "Take the Pro mode",
    supports_transcription: "Turn speech into text",
    supports_speech_synthesis: "Read text aloud",
    supports_audio_input: "Hear sound",
    supports_video_input: "See videos",
    supports_rerank: "Sort search results",
  };
  const USUAL = ["supports_tools", "supports_temperature"];

  // Only sent to a model that can take them, and only over the Responses API.
  const ANSWERS = [
    {
      key: "verbosity",
      ability: "supports_verbosity",
      label: "Length of answers",
      choices: [
        ["low", "Short"],
        ["medium", "Medium"],
        ["high", "Long"],
      ],
    },
    {
      key: "reasoning_mode",
      ability: "supports_pro_mode",
      label: "Pro mode",
      note: "Pro works longer before it answers.",
      choices: [
        ["standard", "Standard"],
        ["pro", "Pro"],
      ],
    },
  ];
  const MEASURED = ["rerank_threshold", "rerank_scale", "rerank_separated"];

  const DEFAULT = "The default model";
  // `none` is what an empty choice means.
  const ROLES = [
    {
      key: "coordinator.model_alias",
      label: "Coordinators",
      note: "Lead other chats and give them their tasks.",
      none: DEFAULT,
      effort: {
        key: "coordinator.reasoning_effort",
        label: "How much coordinators think",
      },
    },
    {
      key: "model.task_alias",
      label: "Sub-agents",
      note: "Do a part of a task for another agent. Not set: what the server's config file says, else the model of the chat.",
      none: "Not set",
      effort: { key: "model.task_effort", label: "How much sub-agents think" },
    },
    {
      key: "judge.model",
      label: "Safety check",
      note: "Judges a step before it runs.",
      none: "The model of the chat",
    },
    {
      key: "judge.output_guard_model",
      label: "Safety check of results",
      note: "Looks for hidden orders in what a tool brings back, if this check is on.",
      none: "The model of the chat",
    },
    {
      key: "channels.default_model_alias",
      label: "Chats from Discord and Slack",
      note: "When no model was chosen there.",
      none: DEFAULT,
    },
    {
      key: "audio.stt_model_alias",
      label: "Listening",
      note: "Turns speech into text. Off: no microphone, and sound files go to the model that describes files.",
      none: "Off",
      ability: "supports_transcription",
      names: ["transcribe", "whisper", "-asr"],
    },
    {
      key: "audio.tts_model_alias",
      label: "Reading aloud",
      note: "Speaks the answers.",
      none: "Off",
      ability: "supports_speech_synthesis",
      names: ["tts-", "-tts"],
    },
    {
      key: "perception.model_alias",
      label: "Describing files",
      note: "Tells a model what is in a picture, PDF or sound file it cannot take itself. Choose one that sees pictures or hears sound.",
      none: "Off",
    },
    {
      key: "tools.reranker_alias",
      label: "Sorting search results",
      note: "Gets the results of web searches, and the texts of tools, skills and memories that are searched.",
      none: "Off",
      ability: "supports_rerank",
    },
  ];
  /** What a model is used for, from the settings that name it. */
  const usesOf = (model) =>
    (model.used_for || []).map((key) =>
      key === "model.default_alias"
        ? DEFAULT
        : (ROLES.find((r) => r.key === key) || { label: key }).label,
    );
  // They are chosen here, so the list of all server settings leaves them out.
  window.MODEL_ROLE_KEYS = ROLES.flatMap((r) => [
    r.key,
    ...(r.effort ? [r.effort.key] : []),
  ]);

  const isObject = (v) =>
    v !== null && typeof v === "object" && !Array.isArray(v);
  const words = (choices, value) =>
    (choices.find(([v]) => v === value) || [value, value])[1];
  const full = (m) =>
    m.alias === m.model ? m.alias : m.alias + " (" + m.model + ")";

  function abilitiesOf(model) {
    try {
      const caps = JSON.parse(model.capabilities || "{}");
      return isObject(caps) ? caps : {};
    } catch {
      return {};
    }
  }

  // ----- the list -----
  let changed = false; // saved here, not yet sent to the nodes
  let list = null;

  /** The words below a model's name. */
  function about(m, isDefault) {
    if (m.source === "removed")
      return "Deleted, but still on the nodes until you send";
    const caps = abilitiesOf(m);
    const size = m.context_window;
    const parts = [
      isDefault && "Default",
      !m.enabled && "Switched off",
      m.model !== m.alias && m.model,
      words(PROVIDERS, m.provider),
      size && (size < 1000 ? size : Math.round(size / 1000) + "k") + " tokens",
      m.source === "config" && "from the server's config file",
      m.temperature != null && "temperature " + m.temperature,
      m.max_tokens != null && "answers up to " + m.max_tokens + " tokens",
      m.reasoning_effort != null &&
        "thinking: " + words(EFFORTS, m.reasoning_effort).toLowerCase(),
      ...ANSWERS.map(
        (a) =>
          caps[a.ability] !== false &&
          a.choices.some(([v]) => v === caps[a.key]) &&
          a.label.toLowerCase() +
            ": " +
            words(a.choices, caps[a.key]).toLowerCase(),
      ),
      m.surface_persisted_reasoning === false && "old thoughts hidden",
      m.replay_reasoning_to_model === true && "gets its old thoughts back",
    ];
    return parts.filter(Boolean).join(", ");
  }

  async function sendToNodes(b) {
    b.disabled = true;
    try {
      const { results } = await ask(MODELS + "/reload", "POST");
      const bad = Object.keys(results || {}).filter(
        (n) => results[n].status !== "ok",
      );
      changed = bad.length > 0;
      if (bad.length)
        showToast("These did not take it: " + bad.join(", "), "error");
      else showToast("All nodes have it");
      window.modelsChanged();
    } catch {
      showToast("Could not reach the nodes", "error");
    }
    b.disabled = false;
  }

  function nodesRow() {
    return row(
      changed ? "The nodes do not have your changes yet" : "Send to the nodes",
      changed
        ? "Chats use them once they are sent."
        : "Nodes read the list of models again when you send it.",
      [
        button("Send", sendToNodes, {
          kind: changed ? "main" : "",
          name: "to the nodes",
        }),
      ],
    );
  }

  /** Store one server setting; true when that worked. */
  async function store(key, value) {
    try {
      const at = SETTINGS + "/" + encodeURIComponent(key);
      // Without a choice the server takes the one it would take by itself.
      if (key === "model.default_alias" && !value) await ask(at, "DELETE");
      else await ask(at, "PUT", { value });
      showToast("Saved");
      return true;
    } catch (err) {
      showToast(err.message, "error");
      return false;
    }
  }

  /** `chosen` is the one in use, `picked` what somebody chose here, if anything. */
  function defaultRow(models, chosen, picked) {
    const label = "Default model";
    if (!holds("admin.settings")) return row(label, chosen || "None");
    const s = select(
      label,
      [
        ["", picked || !chosen ? "As usual" : "As usual: " + chosen],
        ...models.filter((m) => m.enabled).map((m) => [m.alias, full(m)]),
      ],
      picked,
      async (alias) => {
        if (await store("model.default_alias", alias)) changed = true;
        window.modelsChanged();
      },
    );
    s.id = "set-default-model";
    return row(label, "For chats where nobody chose another.", [s], true);
  }

  /** The same rule as model_supports_role in core/audio.py: what is set for
      the model counts, else a well-known name. */
  function canTake(role, m) {
    if (!role.ability) return true;
    const caps = abilitiesOf(m);
    const speech = Boolean(role.names);
    // Anthropic's way of talking has no place for sound.
    if (speech && (m.provider || "openai").startsWith("anthropic"))
      return false;
    if (role.ability === "supports_transcription" && caps.supports_audio_input)
      return true;
    if (role.ability in caps) return Boolean(caps[role.ability]);
    const name = (m.model || "").toLowerCase();
    return speech && role.names.some((part) => name.includes(part));
  }

  async function roleRows(models, usual) {
    const [{ settings: stored }, { schema }] = await Promise.all([
      ask(SETTINGS),
      ask(SETTINGS + "/schema"),
    ]);
    const value = new Map(stored.map((s) => [s.key, s.value || ""]));
    const chooser = (key, label, note, choices) => {
      const s = select(label, choices, value.get(key), async (now) => {
        if (await store(key, now)) value.set(key, now);
        else s.value = value.get(key);
      });
      s.id = "set-" + key;
      return row(label, note, [s], true);
    };
    return ROLES.filter((r) => value.has(r.key)).flatMap((role) => {
      const fit = models.filter((m) => m.enabled && canTake(role, m));
      const rows = [
        chooser(role.key, role.label, role.note, [
          [
            "",
            role.none === DEFAULT && usual ? DEFAULT + ": " + usual : role.none,
          ],
          ...fit.map((m) => [m.alias, full(m)]),
        ]),
      ];
      const levels =
        role.effort && schema.find((s) => s.key === role.effort.key);
      if (levels && value.has(role.effort.key))
        rows.push(
          chooser(
            role.effort.key,
            role.effort.label,
            "",
            (levels.choices || []).map((v) => [
              v,
              v ? words(EFFORTS, v) : "Not set",
            ]),
          ),
        );
      return rows;
    });
  }

  async function loadModels(root) {
    list = root;
    let models, chosen, picked;
    try {
      ({
        models,
        default_alias: chosen,
        chosen_default_alias: picked = "",
      } = await ask(MODELS));
    } catch {
      root.replaceChildren(note("Could not load the models"));
      return;
    }
    if (models.some((m) => m.source === "removed")) changed = true;
    const parts = [];
    // Another right than this page's own.
    if (holds("admin.settings"))
      try {
        parts.push(
          el("h3", "", "Used for"),
          card(...(await roleRows(models, chosen))),
        );
      } catch {
        parts.push(note("Could not load what the models are used for"));
      }
    const tools = el("div", "set-tools");
    tools.append(
      button("Add a model", () => settings().open("model-" + NEW), {
        kind: "main",
      }),
    );
    const rows = models.map((m) => {
      const text = about(m, m.alias === chosen);
      return !m.definition_id
        ? row(m.alias, text)
        : link(m.alias, text, () =>
            settings().open("model-" + m.definition_id),
          );
    });
    const focused = document.activeElement && document.activeElement.id;
    root.replaceChildren(
      ...(changed ? [card(nodesRow()), el("h3", "", "All models")] : []),
      tools,
      rows.length ? card(...rows) : note("There is no model yet"),
      el("h3", "", "In general"),
      card(
        ...(models.length ? [defaultRow(models, chosen, picked)] : []),
        ...(changed ? [] : [nodesRow()]),
        link("Voices for everyone", "Used by people who choose none.", () =>
          settings().open("everyones-voices"),
        ),
      ),
      ...parts,
    );
    if (focused && focused.startsWith("set-"))
      document.getElementById(focused)?.focus();
  }

  // ----- one model -----
  function objectIn(area, name) {
    if (!area.value.trim()) return {};
    let v;
    try {
      v = JSON.parse(area.value);
    } catch {
      v = null;
    }
    if (!isObject(v))
      throw wrong(area, name + " must be a JSON object, like {}");
    return v;
  }

  const pretty = (v) =>
    !v || (isObject(v) && !Object.keys(v).length)
      ? ""
      : JSON.stringify(v, null, 2);

  /** Only the last call within the time counts. */
  function delayed(run) {
    let timer;
    return () => {
      clearTimeout(timer);
      timer = setTimeout(run, 500);
    };
  }

  function form(root, model) {
    const id = model.definition_id || "";
    // Everything stored for it.  What has a control of its own is taken out;
    // the rest is shown as JSON and goes back as it is.
    const rest = abilitiesOf(model);
    const take = (key) => {
      const v = rest[key];
      delete rest[key];
      return v;
    };

    // ----- the basics -----
    const plain = {
      autocomplete: "off",
      autocapitalize: "none",
      spellcheck: "false",
    };
    const alias = input("text", model.alias || "", {
      ...plain,
      maxlength: "64",
    });
    const name = input("text", model.model || "", {
      ...plain,
      maxlength: "128",
      list: "set-known-models",
    });
    const known = el("datalist");
    known.id = "set-known-models";
    const provider = select("Provider", PROVIDERS, model.provider || "openai");
    const address = input("text", model.base_url || "", {
      ...plain,
      inputmode: "url",
    });
    const key = input("password", "", {
      autocomplete: "new-password",
      placeholder: model.api_key ? "Stored" : "",
    });
    const size = input("number", model.context_window || "", {
      min: "0",
      placeholder: "Found by itself",
    });
    const on = toggle(
      "Switched on",
      "People can choose it.",
      model.enabled !== false,
    );
    const isOwn = () => provider.value.endsWith("-compatible");

    // ----- an own server -----
    const compat = isObject(rest.server_compat) ? take("server_compat") : {};
    const {
      server_type = "",
      api_surface = "",
      extra_body,
      ...others
    } = compat;
    const KINDS = [
      ["", "Found by itself"],
      ["vllm", "vLLM"],
      ["llama.cpp", "llama.cpp"],
      ["openai-compatible", "Another one"],
    ];
    const serverType = select("Kind of server", KINDS, server_type);
    const surface = select(
      "API",
      [
        ["", "Usual (Chat Completions)"],
        ["chat", "Always Chat Completions"],
        ["responses", "Responses API"],
      ],
      api_surface,
    );
    const MODES = [
      ["", "No"],
      ["manual", "As the thinking level says"],
      ["adaptive", "Always"],
    ];
    const modeKnown = MODES.some(([v]) => v === (rest.thinking_mode || ""));
    const mode = select(
      "Thinks",
      MODES,
      modeKnown ? take("thinking_mode") || "" : "",
    );
    const modeParam = input("text", rest.thinking_param || "", plain);
    // Without a mode it has no control, so it stays in the JSON.
    if (mode.value) delete rest.thinking_param;
    const levelParam = input("text", (isOwn() && take("effort_param")) || "", {
      ...plain,
      placeholder: "reasoning_effort",
    });
    const extra = input("area", pretty(extra_body), {
      ...plain,
      rows: "3",
      placeholder: '{"skip_special_tokens": false}',
    });

    // ----- what it can do -----
    const measured = {};
    for (const k of MEASURED) if (k in rest) measured[k] = take(k);
    const chosen = {}; // set for this model
    let usual = {}; // from the list of known models
    for (const k of Object.keys(ABILITIES))
      if (k in rest) chosen[k] = Boolean(take(k));
    const can = (k) => chosen[k] ?? usual[k] ?? USUAL.includes(k);

    // ----- how it answers -----
    const temperature = input("number", model.temperature ?? "", {
      min: "0",
      max: "2",
      step: "0.1",
      placeholder: "As for all",
    });
    const longest = input("number", model.max_tokens ?? "", {
      min: "1",
      placeholder: "As for all",
    });
    const effort = select(
      "Thinking level",
      [["", "As for all"], ...EFFORTS],
      model.reasoning_effort ?? "",
    );
    const identity = () =>
      [provider.value, name.value.trim(), isOwn() ? surface.value : ""].join(
        "\n",
      );
    const first = id ? identity() : null;
    let current = identity();
    const usesResponses = () =>
      provider.value === "openai" ||
      (provider.value === "openai-compatible" && surface.value === "responses");
    // A stored choice is kept while the model stays the same, also when the
    // list of known models says it cannot take it: the server decides.
    const answers = ANSWERS.map((a) => {
      const valid = (v) => a.choices.some(([c]) => c === v);
      const control = select(
        a.label,
        [["", "Usual"], ...a.choices],
        "",
        (value) => {
          answer.touched = true;
          if (identity() === first) answer.kept = value;
        },
      );
      const answer = { ...a, control, kept: "", touched: false };
      if (usesResponses() && chosen[a.ability] !== false && valid(rest[a.key]))
        control.value = answer.kept = take(a.key);
      answer.row = line(a.label, a.note, control);
      answer.fits = () =>
        usesResponses() &&
        (can(a.ability) ||
          (identity() === first &&
            !(a.ability in chosen) &&
            Boolean(control.value)));
      return answer;
    });

    const json = input("area", pretty(rest), {
      ...plain,
      rows: "4",
      placeholder: '{"max_output_tokens": 32000}',
    });
    const showOld = toggle(
      "Show old thoughts",
      "What it thought is shown again when a chat is loaded.",
      model.surface_persisted_reasoning !== false,
    );
    const sendOld = toggle(
      "Give old thoughts back to it",
      "Not every model can take them, and it costs more.",
      model.replay_reasoning_to_model === true,
    );

    /** What is stored as the model's abilities; refuses broken JSON. */
    function abilities() {
      const caps = objectIn(json, "Other values");
      if (mode.value) {
        caps.thinking_mode = mode.value;
        if (modeParam.value.trim())
          caps.thinking_param = modeParam.value.trim();
      }
      if (isOwn()) {
        if (levelParam.value.trim())
          caps.effort_param = levelParam.value.trim();
        const server = { ...others };
        if (provider.value === "openai-compatible") {
          if (serverType.value) server.server_type = serverType.value;
          if (surface.value) server.api_surface = surface.value;
        }
        const more = objectIn(extra, "Extra values");
        if (extra.value.trim()) server.extra_body = more;
        if (Object.keys(server).length) caps.server_compat = server;
      }
      // What was typed as JSON wins over the controls.
      for (const k of Object.keys(chosen))
        if (!(k in caps)) caps[k] = chosen[k];
      if (usesResponses())
        for (const a of answers) {
          if (a.touched && identity() === first) delete caps[a.key];
          if (!(a.key in caps) && a.control.value && a.fits())
            caps[a.key] = a.control.value;
        }
      for (const k of Object.keys(measured))
        if (!(k in caps)) caps[k] = measured[k];
      return caps;
    }

    // ----- asking the server while typing -----
    const banner = note("");
    banner.hidden = true;
    let asked = 0;
    async function lookUp() {
      const mine = ++asked;
      const model = name.value.trim();
      if (!model || isOwn()) return;
      const which = new URLSearchParams({ provider: provider.value, model });
      const found = await ask(
        "/v1/api/admin/model-capabilities?" + which,
      ).catch(() => null);
      if (mine !== asked || !found || !found.known) return;
      usual = {};
      for (const k of Object.keys(ABILITIES))
        if (k in found.capabilities) usual[k] = Boolean(found.capabilities[k]);
      if (!Number(size.value) && found.capabilities.context_window)
        size.value = found.capabilities.context_window;
      banner.textContent =
        "pebble knows " +
        model +
        ". What it can do is filled in, change only what differs.";
      banner.hidden = false;
      draw();
    }
    let laddered = 0;
    /** Says at each thinking level what this model really gets. */
    async function levels() {
      const mine = ++laddered;
      const model = name.value.trim();
      let ladder = null;
      if (model)
        try {
          const found = await ask(
            "/v1/api/admin/models/effort-ladder",
            "POST",
            {
              provider: provider.value,
              model,
              capabilities: abilities(),
              api_surface: isOwn() ? surface.value : "",
            },
          );
          ladder = found.ladder;
        } catch {
          // only an explanation, and half-typed JSON is normal here
        }
      if (mine === laddered) window._annotateEffortSelect(effort, ladder);
    }
    async function suggest() {
      const which = new URLSearchParams({ provider: provider.value });
      const found = await ask(
        "/v1/api/admin/model-capabilities/known?" + which,
      ).catch(() => ({}));
      offer(found.models || []);
    }
    function offer(names) {
      known.replaceChildren(
        ...names.map((n) => {
          const option = el("option");
          option.value = n;
          return option;
        }),
      );
    }
    const lookUpSoon = delayed(lookUp);
    const levelsSoon = delayed(levels);

    function otherModel() {
      const now = identity();
      if (now !== current)
        for (const a of answers) a.control.value = now === first ? a.kept : "";
      current = now;
      asked++; // an answer still under way is about another model
      usual = {};
      banner.hidden = true;
      forget();
      draw();
      lookUpSoon();
      levelsSoon();
    }

    // ----- trying it -----
    const result = el("div");
    result.setAttribute("role", "status");
    let tried = 0;
    function forget() {
      tried++;
      result.replaceChildren();
    }
    const say = (...lines) =>
      result.replaceChildren(...lines.map((t) => note(t)));

    function fillIn(found) {
      const caps = found.suggested_capabilities || {};
      const server = found.suggested_server_compat || {};
      const offered = (s, v) => [...s.children].some((o) => o.value === v);
      if (!Number(size.value) && found.context_window)
        size.value = found.context_window;
      for (const type of [found.server_type, server.server_type])
        if (type && !serverType.value && offered(serverType, type))
          serverType.value = type;
      if (!mode.value && offered(mode, caps.thinking_mode))
        mode.value = caps.thinking_mode;
      if (!modeParam.value && caps.thinking_param)
        modeParam.value = caps.thinking_param;
      if (
        !surface.value &&
        server.api_surface &&
        offered(surface, server.api_surface)
      )
        surface.value = server.api_surface;
      if (!extra.value.trim()) extra.value = pretty(server.extra_body);
      current = identity();
      return Boolean(
        found.suggested_capabilities || found.suggested_server_compat,
      );
    }

    async function tryIt(b) {
      forget();
      const mine = tried;
      const sorts = can("supports_rerank");
      b.disabled = true;
      say(sorts ? "Trying it, this takes a moment…" : "Trying it…");
      try {
        const found = await ask(MODELS + "/detect", "POST", {
          provider: provider.value,
          base_url: address.value.trim(),
          model: name.value.trim(),
          ...(key.value && { api_key: key.value }),
          ...(id && { definition_id: id }),
          ...(sorts && { supports_rerank: true }),
        });
        if (mine !== tried) return;
        if (found.error && !found.reachable)
          say("It does not answer: " + found.error);
        else {
          const names = found.available_models || [];
          const lines = ["It answers."];
          if (found.model_found === false)
            lines.push(
              name.value.trim() +
                " is not there." +
                (names.length
                  ? " There " +
                    (names.length === 1 ? "is " : "are ") +
                    names.slice(0, 8).join(", ") +
                    (names.length > 8
                      ? " and " + (names.length - 8) + " more"
                      : "") +
                    "."
                  : ""),
            );
          if (names.length) offer(names);
          if (found.context_window)
            lines.push(
              "It reads " +
                found.context_window.toLocaleString() +
                " tokens at once.",
            );
          if (found.server_type)
            lines.push("Kind of server: " + words(KINDS, found.server_type));
          if (fillIn(found)) lines.push("What fits this server is filled in.");
          for (const k of MEASURED)
            if (sorts && k in (found.capabilities || {}))
              measured[k] = found.capabilities[k];
          if (found.rerank_calibration_note)
            lines.push(found.rerank_calibration_note);
          say(...lines);
          draw();
          levelsSoon();
        }
      } catch (err) {
        if (mine === tried) say("That did not work: " + err.message);
      } finally {
        b.disabled = false;
      }
    }

    async function measure(b) {
      b.disabled = true;
      try {
        const m = await ask(at(id) + "/calibrate", "POST");
        if (m.error) throw new Error(m.error);
        measured.rerank_scale = m.raw_scale;
        measured.rerank_separated = m.separated;
        measured.rerank_threshold = m.suggested_threshold ?? 0;
        changed = true;
        showToast("Measured and saved");
      } catch (err) {
        showToast(err.message, "error"); // what was measured before still holds
      }
      draw();
    }

    // ----- what is shown now -----
    const serverRow = line("Kind of server", "", serverType);
    const surfaceRow = line("API", "How pebble talks to it.", surface);
    const paramRow = line(
      "Name of the thinking switch",
      "In the model's chat template. Granite and DeepSeek call it thinking.",
      modeParam,
    );
    const own = fold(
      "Own server",
      "How it is asked, and what it needs besides.",
      serverRow,
      surfaceRow,
      line("Thinks", "Through the model's chat template.", mode),
      paramRow,
      line(
        "Name of the thinking level",
        "In the model's chat template. Empty if it has none.",
        levelParam,
      ),
      line("Extra values", "JSON that goes with every request.", extra),
    );
    const switches = new Map(
      Object.entries(ABILITIES).map(([k, label]) => {
        const t = toggle(label, "", can(k));
        t.input.addEventListener("change", () => {
          chosen[k] = t.input.checked;
          draw();
          levelsSoon();
        });
        return [k, t];
      }),
    );
    const skills = fold(
      "What it can do",
      "",
      ...[...switches.values()].map((t) => t.row),
    );
    let sorting = el("div");

    function draw() {
      const [, , usualAddress, example] =
        PROVIDERS.find(([p]) => p === provider.value) || [];
      address.setAttribute("placeholder", usualAddress || "");
      name.setAttribute("placeholder", example || "");
      own.box.hidden = !isOwn();
      serverRow.hidden = surfaceRow.hidden =
        provider.value !== "openai-compatible";
      paramRow.hidden = !mode.value;
      if (mode.value && !modeParam.value) modeParam.value = "enable_thinking";
      for (const a of answers) a.row.hidden = !a.fits();
      for (const [k, t] of switches) {
        t.input.checked = can(k);
        t.note.textContent =
          k in chosen ? "Set here" : k in usual ? "Known" : "Usual";
      }
      skills.say(
        Object.keys(ABILITIES)
          .filter(can)
          .map((k) => ABILITIES[k])
          .join(", ") || "Nothing special",
      );
      const now = row(
        "Sorting search results",
        !measured.rerank_scale
          ? "Not measured yet. Trying it measures it."
          : measured.rerank_separated
            ? "Measured. Results below " +
              Number(measured.rerank_threshold).toFixed(2) +
              " are left out."
            : "Measured, but it cannot tell good results from bad ones. Check how it is served.",
        id ? [button("Measure again", measure)] : [],
      );
      now.hidden = !can("supports_rerank");
      sorting.replaceWith(now);
      sorting = now;
    }

    name.addEventListener("input", otherModel);
    surface.addEventListener("change", otherModel);
    provider.addEventListener("change", () => {
      otherModel();
      suggest();
    });
    for (const i of [address, key]) i.addEventListener("input", forget);
    mode.addEventListener("change", () => {
      draw();
      levelsSoon();
    });
    for (const i of [modeParam, levelParam])
      i.addEventListener("input", levelsSoon);
    json.addEventListener("input", () => {
      for (const a of answers) a.touched = false; // the last one typed counts
      levelsSoon();
    });

    // ----- saving -----
    function number(i, whole, least, most, text) {
      const typed = i.value.toString().trim();
      if (!typed && !i.validity?.badInput) return null;
      const n = Number(typed);
      if (
        !typed ||
        !(n >= least && n <= most) ||
        (whole && !Number.isInteger(n))
      )
        throw wrong(i, text);
      return n;
    }

    function collect() {
      const called = alias.value.trim();
      if (!called) throw wrong(alias, "A name is needed");
      if (!/^[a-zA-Z0-9._-]+$/.test(called))
        throw wrong(alias, "The name may have letters, digits and . _ - only");
      if (!name.value.trim()) throw wrong(name, "Which model is it?");
      const most = Number.MAX_SAFE_INTEGER;
      return {
        alias: called,
        model: name.value.trim(),
        provider: provider.value,
        base_url: address.value.trim(),
        context_window:
          number(
            size,
            true,
            0,
            most,
            "Tokens at once must be a whole number",
          ) || 0,
        capabilities: abilities(),
        enabled: on.input.checked,
        temperature: number(
          temperature,
          false,
          0,
          2,
          "Temperature goes from 0 to 2",
        ),
        max_tokens: number(
          longest,
          true,
          1,
          most,
          "The longest answer is at least 1 token",
        ),
        reasoning_effort: effort.value || null,
        surface_persisted_reasoning: showOld.input.checked,
        replay_reasoning_to_model: sendOld.input.checked,
        ...(key.value && { api_key: key.value }),
      };
    }

    const inputs = [alias, name, size, temperature, longest, extra, json];
    async function save() {
      let body;
      try {
        body = collect();
        pointOut(null, inputs);
      } catch (err) {
        pointOut(err, inputs);
        throw err;
      }
      await ask(id ? at(id) : MODELS, id ? "PUT" : "POST", body);
      changed = true;
      showToast(id ? "Model saved" : "Model added");
      settings().open("models");
    }

    function remove(b) {
      const uses = usesOf(model);
      const question =
        "Delete the model " +
        model.alias +
        "?" +
        (uses.length ? " It is in use for: " + uses.join(", ") + "." : "") +
        " This cannot be undone.";
      if (!window.confirm(question)) return;
      b.disabled = true;
      ask(at(id), "DELETE")
        .then(() => {
          changed = true;
          showToast("Model deleted");
          settings().open("models");
        })
        .catch((err) => {
          b.disabled = false;
          showToast(err.message, "error");
        });
    }

    const trying = row(
      "Try it",
      "Asks the server, and fills in what it says.",
      [button("Try", tryIt)],
    );
    draw();
    root.replaceChildren(
      card(
        line("Name", "What people see and choose.", alias),
        line("Provider", "", provider),
        line("Model", "As the provider calls it.", name),
        line("Address", "Empty for the provider's usual one.", address),
        line(
          "API key",
          "Never shown again." +
            (model.api_key ? " Empty keeps the stored one, for the same address." : ""),
          key,
        ),
        line("Tokens at once", "How much it can read.", size),
        on.row,
        trying,
        sorting,
      ),
      known,
      result,
      banner,
      el("h3", "", "More"),
      fold(
        "How it answers",
        "Temperature, length, thinking.",
        line("Temperature", "0 is strict, 2 is wild.", temperature),
        line("Longest answer", "In tokens.", longest),
        line("Thinking level", "", effort),
        ...answers.map((a) => a.row),
        showOld.row,
        sendOld.row,
      ).box,
      own.box,
      skills.box,
      fold(
        "Other values",
        "For what has no switch here.",
        line("Other values", "JSON. It wins over the switches above.", json),
      ).box,
      ...saving(id ? "Save" : "Add", save, () => settings().open("models")),
      ...(id
        ? [
            el("h3", "", "Delete"),
            card(
              row("Delete this model", "This cannot be undone.", [
                button("Delete", remove, { kind: "bad" }),
              ]),
            ),
          ]
        : []),
    );
    suggest();
    lookUp();
    levels();
  }

  async function renderModel(root, page, id) {
    if (id === NEW) {
      form(root, {});
      return;
    }
    let model;
    try {
      model = await ask(at(id));
    } catch {
      root.replaceChildren(note("Could not load this model"));
      return;
    }
    settings().describe(page, { label: model.alias, lead: "" });
    form(root, model);
  }

  /* Effort-ladder annotation: each knob position states, in plain words,
     what the request will carry — from the server-computed projection
     (providers/effort_ladder.py — equal "effective" tokens ⇒ identical
     requests).  A position whose delivered level matches its name stays
     plain ("Max"); a snapped position says so ("Low — sends high"); the
     adaptive none position warns "thinking stays on"; budget detail
     lives in the tooltip.  Never label a position after a sibling that
     shares its token — that rendered "Max (= minimal)", implying a
     downgrade the wire doesn't contain.  skill_settings.js uses it too. */
  function _annotateEffortSelect(sel, ladder) {
    if (!sel) return;
    const byVal = {};
    (ladder || []).forEach(function (row) {
      byVal[row.value] = row.effective;
    });
    Array.from(sel.options).forEach(function (opt) {
      if (!opt.value) return; // "" = inherit-the-default option
      if (!opt.dataset.baseLabel) opt.dataset.baseLabel = opt.textContent;
      let label = opt.dataset.baseLabel;
      let title = "";
      const eff = byVal[opt.value];
      if (eff !== undefined) {
        title = "sends: " + eff;
        if (eff === "default") {
          label += " — model default";
        } else if (eff === "on") {
          // Local adaptive lane, none position: we send only the thinking
          // toggle (no effort grade exists), so the knob can't turn
          // thinking off — that is the whole story here.
          label += " — thinking stays on";
        } else if (eff === "adaptive") {
          // Native Anthropic adaptive: thinking is ALWAYS on and an effort
          // level rides output_config on every graded position, so
          // "thinking stays on" is true everywhere and not what sets the
          // none position apart.  What "none" uniquely means is that no
          // effort is pinned — the model self-regulates it.
          label += " — model sets effort";
        } else if (eff !== "off") {
          // "off" needs no echo on the none position.  Otherwise strip
          // the toggle prefix and budget qualifier ("on+high" → "high",
          // "high·budget:16384" → "high", bare "budget:4096" → "" = no
          // suffix); the tooltip keeps the full token.
          const wire = eff.replace(/^on\+/, "").replace(/(^|·)budget:\d+$/, "");
          if (wire && wire !== opt.value) label += " — sends " + wire;
        }
      }
      opt.textContent = label;
      opt.title = title;
    });
  }
  window._annotateEffortSelect = _annotateEffortSelect;
  window.loadModels = loadModels;
  window.modelPage = (page, id) => ({
    id: page,
    label: id === NEW ? "New model" : "Model",
    lead: id === NEW ? "From a provider, or from a server of your own." : "",
    parent: "models",
    render: (root) => renderModel(root, page, id),
  });
  /** Somebody changed a model or its use: the open list shows it. */
  window.modelsChanged = () => {
    if (list && list.isConnected) loadModels(list);
  };
})();
