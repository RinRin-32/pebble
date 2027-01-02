// Voice mode: a full-screen spoken conversation with a live session.
//
// One WebSocket (server.py voice_socket) takes recorded utterances up and
// brings captions and audio back.  Nothing is transcribed: each recording is
// sent through the pane's ordinary send to a model that hears it, so the chat
// underneath is the same conversation.

import { agentName } from "./agent_name.js";

const MIC_RATE = 16000;
const BLOCK_MS = 20;
const PRE_ROLL_MS = 300; // kept from before speech was noticed
const END_SILENCE_MS = 800;
const MIN_SPEECH_MS = 240;
const MAX_UTTERANCE_MS = 60000;
const MIN_BUFFER = 4800; // samples joined into one scheduled buffer (0.2 s)
const RECONNECT_TRIES = 4;
// The camera: one picture a second, the rate the model watches video at.
const FRAME_MS = 1000;
const FRAME_SIDE = 640;
const MAX_FRAMES = 8;
// A second tap meant for the last approval must not answer the next one.
const APPROVAL_GUARD_MS = 600;
const APPROVAL_FALLBACK_MS = 3000;
const FRAMES_BEFORE_MS = 3000; // "what is this?" comes after showing it

// Decides from loudness alone when someone starts and stops talking.  It
// follows the room's noise floor, and asks for louder, longer sound while the
// reply is playing, against what is left of its echo.  Only a little: browsers
// cancel echo by turning the whole microphone down, your voice included.
export class SpeechDetector {
  constructor() {
    this.floor = 0.004;
    this.active = false;
    this.loudMs = 0;
    this.quietMs = 0;
    this.totalMs = 0;
    this.voicedMs = 0;
  }

  // Returns "start", "end", "cancel" (it was only a noise) or "".
  push(rms, ms, playing) {
    const threshold = Math.max(0.012, this.floor * 3) * (playing ? 1.5 : 1);
    if (!this.active) {
      if (rms < threshold) {
        this.floor += (rms - this.floor) * 0.05;
        // Speech has gaps between syllables: forget it gradually.
        this.loudMs = Math.max(0, this.loudMs - ms / 4);
        return "";
      }
      this.loudMs += ms;
      // A steady hum slowly becomes the floor instead of speech.
      this.floor += (rms - this.floor) * 0.002;
      if (this.loudMs < (playing ? 160 : 80)) return "";
      this.active = true;
      this.quietMs = 0;
      this.totalMs = this.voicedMs = this.loudMs;
      return "start";
    }
    this.totalMs += ms;
    if (rms < Math.max(0.008, this.floor * 2)) this.quietMs += ms;
    else {
      this.quietMs = 0;
      this.voicedMs += ms;
    }
    if (this.quietMs < END_SILENCE_MS && this.totalMs < MAX_UTTERANCE_MS)
      return "";
    this.active = false;
    this.loudMs = 0;
    return this.voicedMs < MIN_SPEECH_MS ? "cancel" : "end";
  }
}

export function encodeWav(blocks, rate) {
  const samples = blocks.reduce((n, b) => n + b.length, 0);
  const view = new DataView(new ArrayBuffer(44 + samples * 2));
  const ascii = (at, text) => {
    for (let i = 0; i < text.length; i++)
      view.setUint8(at + i, text.charCodeAt(i));
  };
  ascii(0, "RIFF");
  view.setUint32(4, 36 + samples * 2, true);
  ascii(8, "WAVEfmt ");
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true);
  view.setUint16(22, 1, true);
  view.setUint32(24, rate, true);
  view.setUint32(28, rate * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  ascii(36, "data");
  view.setUint32(40, samples * 2, true);
  let at = 44;
  for (const block of blocks) {
    for (const x of block) {
      view.setInt16(at, Math.max(-1, Math.min(1, x)) * 32767, true);
      at += 2;
    }
  }
  return view.buffer;
}

// The kept frames that go with something said since `startedAt`.
export function framesFor(kept, startedAt) {
  return kept.filter((f) => f.at >= startedAt - FRAMES_BEFORE_MS);
}

// Plays s16le chunks back to back.
class Player {
  constructor(ctx, onDrained) {
    this.ctx = ctx;
    this.rate = 24000;
    this.onDrained = onDrained;
    this.sources = new Set();
    this.pending = [];
    this.pendingSize = 0;
    this.nextAt = 0;
    this.captions = []; // { at, text, language }, shown as each is spoken
    this.caption = null; // waiting for the audio it belongs to
    this.analyser = ctx.createAnalyser();
    this.analyser.fftSize = 512;
    this.analyser.connect(ctx.destination);
  }

  get playing() {
    return this.sources.size > 0 || this.pendingSize > 0;
  }

  push(buffer) {
    const chunk = new Int16Array(buffer);
    this.pending.push(chunk);
    this.pendingSize += chunk.length;
    // The first piece plays at once; later ones are joined, because every
    // buffer edge is a chance for a click.
    if (!this.sources.size || this.pendingSize >= MIN_BUFFER) this.flush();
  }

  flush() {
    if (!this.pendingSize) return;
    const buffer = this.ctx.createBuffer(1, this.pendingSize, this.rate);
    const out = buffer.getChannelData(0);
    let at = 0;
    for (const chunk of this.pending)
      for (const x of chunk) out[at++] = x / 32768;
    this.pending = [];
    this.pendingSize = 0;
    const source = this.ctx.createBufferSource();
    source.buffer = buffer;
    source.connect(this.analyser);
    this.nextAt = Math.max(this.nextAt, this.ctx.currentTime + 0.06);
    source.start(this.nextAt);
    if (this.caption) {
      this.captions.push({ at: this.nextAt, ...this.caption });
      this.caption = null;
    }
    this.nextAt += buffer.duration;
    this.sources.add(source);
    source.onended = () => {
      this.sources.delete(source);
      if (!this.playing) this.onDrained();
    };
  }

  // What should be on screen now, if it has changed.
  dueCaption() {
    let due = null;
    while (this.captions.length && this.captions[0].at <= this.ctx.currentTime)
      due = this.captions.shift();
    return due;
  }

  stop() {
    for (const source of this.sources) {
      source.onended = null;
      source.stop();
    }
    this.sources.clear();
    this.pending = [];
    this.pendingSize = 0;
    this.nextAt = 0;
    this.captions = [];
    this.caption = null;
  }

  level() {
    const data = new Float32Array(this.analyser.fftSize);
    this.analyser.getFloatTimeDomainData(data);
    return rmsOf(data);
  }
}

function rmsOf(block) {
  let sum = 0;
  for (const x of block) sum += x * x;
  return Math.sqrt(sum / block.length);
}

const STATUS = {
  connecting: "Connecting…",
  listening: "Listening",
  hearing: "Listening",
  sending: "One moment…",
  thinking: "Thinking…",
  speaking: "Tap to interrupt",
  approval: "Needs your approval",
  muted: "Microphone off",
  failed: "Voice mode stopped",
};

// With a name for the agent.  What it asks for stays as it is.
const NAMED = {
  listening: "is listening",
  hearing: "is listening",
  thinking: "is thinking…",
};

export function statusText(state, name) {
  return name && NAMED[state] ? `${name} ${NAMED[state]}` : STATUS[state];
}

function button(className, label) {
  const el = document.createElement("button");
  el.type = "button";
  el.className = className;
  el.setAttribute("aria-label", label);
  el.title = label;
  return el;
}

function icon(name) {
  const el = document.createElement("span");
  el.className = name;
  el.setAttribute("aria-hidden", "true");
  return el;
}

function buildView() {
  const root = document.createElement("div");
  root.className = "voice";
  root.setAttribute("role", "dialog");
  root.setAttribute("aria-label", "Voice mode");
  const chat = button("voice-chat", "Show the chat");
  chat.textContent = "Show chat";
  const orb = button("voice-orb", "Interrupt");
  const status = document.createElement("div");
  status.className = "voice-status";
  status.setAttribute("role", "status");
  const caption = document.createElement("p");
  caption.className = "voice-caption";
  const words = document.createElement("div");
  words.className = "voice-words";
  words.append(caption);
  const mute = button("voice-mute", "Turn the microphone off");
  mute.setAttribute("aria-pressed", "false");
  mute.append(icon("icon-mic"));
  const camera = button("voice-camera", "Turn the camera on");
  camera.setAttribute("aria-pressed", "false");
  camera.hidden = true; // until the server says the model can watch
  camera.append(icon("icon-camera"));
  const flip = button("voice-flip", "Switch camera");
  flip.append(icon("icon-flip"));
  const picture = document.createElement("video");
  picture.muted = picture.playsInline = picture.autoplay = true;
  picture.setAttribute("aria-label", "Your camera");
  const seen = document.createElement("div");
  seen.className = "voice-seen";
  seen.hidden = true;
  seen.append(picture, flip);
  const ask = document.createElement("div");
  ask.className = "voice-ask";
  ask.hidden = true;
  ask.tabIndex = -1;
  ask.setAttribute("role", "alertdialog");
  ask.setAttribute("aria-label", "Tool approval required");
  const end = button("voice-end", "End voice mode");
  end.append(icon("voice-x"));
  const bar = document.createElement("div");
  bar.className = "voice-bar";
  bar.append(mute, camera, end);
  root.append(chat, seen, orb, status, words, ask, bar);
  return {
    root,
    chat,
    orb,
    status,
    caption,
    mute,
    camera,
    flip,
    picture,
    seen,
    ask,
    end,
  };
}

function micError(err) {
  if (err && err.name === "NotAllowedError")
    return "Allow the microphone for this site, then try again.";
  if (err && err.name === "NotFoundError") return "No microphone was found.";
  return "The microphone could not be opened.";
}

function cameraError(err) {
  if (err && err.name === "NotAllowedError")
    return "Allow the camera for this site, then try again.";
  if (err && err.name === "NotFoundError") return "No camera was found.";
  return "The camera could not be opened.";
}

// opts.session: { url, onSay(attachments), onInterrupt(),
// onApproval(show) }, or a promise of one when
// the session is still being created (sound has to start inside the click).
// opts.onClose()
export function openVoiceMode(opts) {
  const view = buildView();
  const AudioCtx = window.AudioContext || window.webkitAudioContext;
  // Two contexts, made now while the click still counts: playback can then be
  // paused without stopping the microphone.
  const micCtx = new AudioCtx();
  const playCtx = new AudioCtx();
  const detector = new SpeechDetector();
  const player = new Player(playCtx, refresh);

  let session = null;
  let socket = null;
  let stream = null;
  let wakeLock = null;
  let tries = 0;
  let ready = false;
  let closed = false;
  let failed = false;
  let muted = false;
  let docked = false;
  let discarding = false; // audio of an interrupted reply is still arriving
  let sessionState = "idle";
  let approval = false; // the session waits for one
  let approvalTimer = 0;
  let sending = 0; // recordings on their way to the server
  let unsent = []; // attachments waiting for the turn to end
  let silent = null; // a language the speech server has no voice for
  let recording = null; // blocks of the utterance being spoken
  let recordingFrom = 0;
  let camera = null; // the camera's MediaStream while it is on
  let cameraAsked = 0; // the latest request to open it
  let facing = "environment"; // phones: what is in front of you, first
  let frameTimer = 0;
  let kept = []; // { at, blob }, the last pictures
  let preRoll = [];
  let micLevel = 0;
  let frame = 0;
  const inerted = [];

  function current() {
    if (failed) return "failed";
    if (!ready) return "connecting";
    if (recording) return "hearing";
    if (sending) return "sending";
    if (approval || !view.ask.hidden) return "approval";
    if (player.playing) return "speaking";
    if (sessionState !== "idle" && sessionState !== "error") return "thinking";
    return muted ? "muted" : "listening";
  }

  function refresh() {
    if (closed) return;
    const state = current();
    if (view.root.dataset.state === state) return;
    view.root.dataset.state = state;
    if (!failed) view.status.textContent = statusText(state, agentName());
    view.orb.disabled = state !== "speaking";
  }

  function fail(message) {
    failed = true;
    ready = false;
    stopMic();
    stopCamera();
    player.stop();
    view.status.textContent = message || STATUS.failed;
    refresh();
  }

  // -- layout: full screen, or a bar with the chat showing behind it --------

  function setDocked(next) {
    docked = next;
    view.root.classList.toggle("voice--docked", docked);
    view.root.setAttribute("aria-modal", String(!docked));
    view.chat.textContent = docked ? "Hide chat" : "Show chat";
    view.chat.setAttribute(
      "aria-label",
      docked ? "Hide the chat" : "Show the chat",
    );
    if (docked) {
      for (const el of inerted.splice(0)) el.inert = false;
      return;
    }
    for (const el of document.body.children) {
      if (el === view.root || el.inert) continue;
      el.inert = true;
      inerted.push(el);
    }
  }

  function showCaption(caption) {
    if (!caption) return;
    view.caption.textContent = caption.text;
    view.caption.lang = caption.language || "";
  }

  // A sentence in a language without a voice has no audio to wait for.
  function showSilent() {
    const caption = player.caption;
    if (!caption || caption.language !== silent) return;
    player.caption = null;
    showCaption({ ...caption, text: caption.text + " (no voice for this)" });
  }

  function animate() {
    showCaption(player.dueCaption());
    const level = player.playing ? player.level() : micLevel;
    view.orb.style.setProperty(
      "--level",
      Math.min(1, level * (player.playing ? 5 : 9)).toFixed(3),
    );
    frame = requestAnimationFrame(animate);
  }

  // -- microphone ------------------------------------------------------------

  async function startMic() {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia)
      throw new Error("insecure");
    // iOS: play through the loudspeaker while the microphone is on.
    if (navigator.audioSession) navigator.audioSession.type = "play-and-record";
    const got = await navigator.mediaDevices.getUserMedia({
      audio: {
        echoCancellation: true,
        noiseSuppression: true,
        autoGainControl: true,
      },
    });
    if (closed) {
      got.getTracks().forEach((t) => t.stop());
      return;
    }
    stream = got;
    await micCtx.audioWorklet.addModule(
      new URL("./voice_worklet.js", import.meta.url).href,
    );
    if (closed) return;
    const tap = new AudioWorkletNode(micCtx, "pebble-mic");
    tap.port.onmessage = (e) => onBlock(e.data);
    micCtx.createMediaStreamSource(stream).connect(tap);
    // Pulled by the graph, but silent: the worklet writes no output.
    tap.connect(micCtx.destination);
  }

  function stopMic() {
    if (stream) stream.getTracks().forEach((t) => t.stop());
    stream = null;
    recording = null;
  }

  // -- camera ----------------------------------------------------------------

  function stopCamera() {
    cameraAsked += 1;
    clearInterval(frameTimer);
    if (camera) camera.getTracks().forEach((t) => t.stop());
    camera = null;
    kept = [];
    view.picture.srcObject = null;
    syncCamera();
  }

  function syncCamera() {
    const on = !!camera;
    view.seen.hidden = !on;
    view.root.classList.toggle("voice--camera", on);
    view.camera.setAttribute("aria-pressed", String(on));
    const label = on ? "Turn the camera off" : "Turn the camera on";
    view.camera.setAttribute("aria-label", label);
    view.camera.title = label;
  }

  async function startCamera() {
    stopCamera();
    const asked = cameraAsked;
    let got;
    try {
      got = await navigator.mediaDevices.getUserMedia({
        video: { facingMode: facing, width: { ideal: 1280 } },
      });
    } catch (err) {
      if (!closed && asked === cameraAsked)
        view.caption.textContent = cameraError(err);
      return;
    }
    if (closed || failed || asked !== cameraAsked) {
      got.getTracks().forEach((t) => t.stop());
      return;
    }
    camera = got;
    // Unplugged, or taken back in the browser's own controls.
    got.getVideoTracks()[0].onended = () => camera === got && stopCamera();
    const user = got.getVideoTracks()[0].getSettings().facingMode;
    view.picture.classList.toggle("voice-mirror", user !== "environment");
    view.picture.srcObject = got;
    view.picture.onloadeddata = keepFrame;
    view.picture.play().catch(() => {});
    frameTimer = setInterval(keepFrame, FRAME_MS);
    syncCamera();
    const devices = await navigator.mediaDevices.enumerateDevices();
    view.flip.hidden =
      devices.filter((d) => d.kind === "videoinput").length < 2;
  }

  function keepFrame() {
    const { videoWidth: w, videoHeight: h } = view.picture;
    if (!w || document.hidden) return;
    const source = camera;
    const at = performance.now();
    const scale = Math.min(1, FRAME_SIDE / Math.max(w, h));
    const canvas = document.createElement("canvas");
    canvas.width = Math.round(w * scale);
    canvas.height = Math.round(h * scale);
    canvas
      .getContext("2d")
      .drawImage(view.picture, 0, 0, canvas.width, canvas.height);
    const shape = canvas.width + "x" + canvas.height;
    canvas.toBlob(
      (blob) => {
        if (!blob || camera !== source) return;
        // Turning the phone changes the shape, and one clip has one shape.
        kept = kept.filter((f) => f.shape === shape);
        kept.push({ at, blob, shape });
        if (kept.length > MAX_FRAMES) kept.shift();
      },
      "image/jpeg",
      0.75,
    );
  }

  function onBlock(block) {
    if (closed || failed || !ready || muted) return;
    micLevel = rmsOf(block);
    const event = detector.push(micLevel, BLOCK_MS, player.playing);
    if (recording) recording.push(block);
    else {
      preRoll.push(block);
      if (preRoll.length > PRE_ROLL_MS / BLOCK_MS + 12) preRoll.shift();
    }
    if (event === "start") {
      recording = preRoll;
      recordingFrom = performance.now();
      preRoll = [];
      // Only paused: the reply is dropped once this turns out to be words.
      playCtx.suspend();
    } else if (event) {
      const blocks = recording;
      recording = null;
      if (event === "end" && socket && socket.readyState === 1) {
        sending += 1;
        for (const f of framesFor(kept, recordingFrom)) socket.send(f.blob);
        socket.send(encodeWav(blocks, MIC_RATE));
      } else playCtx.resume();
    }
    refresh();
  }

  function interrupt() {
    if (!player.playing && sessionState === "idle") return;
    player.stop();
    discarding = true;
    socket.send(JSON.stringify({ type: "interrupt" }));
    session.onInterrupt();
  }

  // A turn takes no recordings once it is running, so they wait for its end.
  function say() {
    if (!unsent.length || !["idle", "error"].includes(sessionState)) return;
    view.caption.textContent = "";
    sessionState = "thinking";
    session.onSay(unsent.splice(0));
  }

  // -- approvals ---------------------------------------------------------------

  function showApproval(card) {
    if (closed) return;
    view.ask.replaceChildren(...(card ? [card] : []));
    view.ask.hidden = !card;
    view.root.classList.toggle("voice--asking", !!card);
    if (card) {
      card.inert = true;
      setTimeout(() => (card.inert = false), APPROVAL_GUARD_MS);
      if (!docked) view.ask.focus();
    } else approval = false;
    refresh();
  }

  // -- socket ----------------------------------------------------------------

  function onMessage(msg) {
    if (msg.type === "ready") {
      ready = true;
      tries = 0;
      player.rate = msg.sample_rate;
      view.camera.hidden = !msg.video;
    } else if (msg.type === "heard") {
      sending = Math.max(0, sending - 1);
      unsent.push(...msg.attachments);
      // Talking over a reply replaces it; during silent work it waits.
      if (player.playing) interrupt();
      playCtx.resume();
      say();
    } else if (msg.type === "caption") {
      player.flush();
      showSilent();
      if (!discarding)
        player.caption = { text: msg.text, language: msg.language };
    } else if (msg.type === "state") {
      player.flush();
      showSilent();
      sessionState = msg.state;
      say();
    } else if (msg.type === "approval") {
      approval = msg.pending;
      clearTimeout(approvalTimer);
      // The card comes from the chat.  If it does not, show the chat itself.
      if (approval)
        approvalTimer = setTimeout(
          () => !closed && approval && view.ask.hidden && setDocked(true),
          APPROVAL_FALLBACK_MS,
        );
    } else if (msg.type === "stopped") {
      discarding = false;
    } else if (msg.type === "no_voice") {
      silent = msg.language;
      showSilent();
    } else if (msg.type === "error") {
      sending = 0;
      playCtx.resume();
      if (msg.fatal) fail(msg.message);
      else view.caption.textContent = msg.message;
    }
    refresh();
  }

  function connect() {
    const url = new URL(session.url, location.href);
    url.protocol = url.protocol.replace("http", "ws");
    socket = new WebSocket(url);
    socket.binaryType = "arraybuffer";
    socket.onmessage = (e) => {
      if (closed) return;
      if (typeof e.data === "string") onMessage(JSON.parse(e.data));
      else if (!discarding) {
        player.push(e.data);
        refresh();
      }
    };
    socket.onclose = () => {
      if (closed || failed) return;
      ready = false;
      discarding = false;
      sending = 0;
      recording = null;
      playCtx.resume();
      if (++tries > RECONNECT_TRIES) fail("The connection was lost.");
      else setTimeout(() => !closed && connect(), 400 * 2 ** tries);
      refresh();
    };
  }

  async function keepAwake() {
    if (!navigator.wakeLock || document.hidden || closed) return;
    try {
      wakeLock = await navigator.wakeLock.request("screen");
      if (closed) wakeLock.release();
    } catch {
      /* low battery: the screen may sleep */
    }
  }

  function onVisible() {
    if (document.hidden) return;
    keepAwake();
    micCtx.resume();
    if (!recording) playCtx.resume();
  }

  function onKey(e) {
    if (e.key === "Escape") close();
  }

  function close() {
    if (closed) return;
    closed = true;
    cancelAnimationFrame(frame);
    document.removeEventListener("visibilitychange", onVisible);
    document.removeEventListener("keydown", onKey);
    stopMic();
    stopCamera();
    clearTimeout(approvalTimer);
    if (session) session.onApproval(null);
    player.stop();
    if (socket) socket.close();
    micCtx.close();
    playCtx.close();
    if (wakeLock) wakeLock.release();
    if (navigator.audioSession) navigator.audioSession.type = "auto";
    for (const el of inerted) el.inert = false;
    view.root.remove();
    opts.onClose();
  }

  view.end.addEventListener("click", close);
  view.chat.addEventListener("click", () => setDocked(!docked));
  view.orb.addEventListener("click", () => {
    interrupt();
    refresh();
  });
  view.mute.addEventListener("click", () => {
    muted = !muted;
    recording = null;
    micLevel = 0;
    detector.active = false;
    playCtx.resume();
    if (stream) stream.getAudioTracks().forEach((t) => (t.enabled = !muted));
    view.mute.setAttribute("aria-pressed", String(muted));
    refresh();
  });
  view.camera.addEventListener("click", () =>
    camera ? stopCamera() : startCamera(),
  );
  view.flip.addEventListener("click", () => {
    facing = facing === "user" ? "environment" : "user";
    startCamera();
  });
  document.addEventListener("visibilitychange", onVisible);
  document.addEventListener("keydown", onKey);

  document.body.append(view.root);
  setDocked(false);
  refresh();
  view.end.focus();
  micCtx.resume();
  playCtx.resume();
  animate();
  keepAwake();
  Promise.all([
    Promise.resolve(opts.session).then((got) => (session = got)),
    startMic().catch((err) => {
      throw new Error(micError(err));
    }),
  ]).then(
    () => {
      if (closed) return;
      session.onApproval(showApproval);
      connect();
    },
    (err) => !closed && fail(err.message),
  );
  return { close };
}
