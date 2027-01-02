// The name the signed-in person gives their agent, wherever a chat names it.
// Everybody sees their own, also in a shared chat.  Without one the page says
// what it always did.  Approvals never use it.

const ADDRESS = "/v1/api/agent-name";
const CHANGED = "pebble:agent-name";

let name = "";
let asked = 0; // the latest request; an older answer is for somebody gone

export const agentName = () => name;

export function setAgentName(next) {
  asked++;
  name = next || "";
  const root = document.documentElement;
  // chat.css puts it above the answers.
  root.toggleAttribute("data-agent-named", Boolean(name));
  root.style.setProperty("--agent-name", JSON.stringify(name));
  for (const el of document.querySelectorAll("[data-names-agent]"))
    el.dispatchEvent(new Event(CHANGED));
}

/** Calls `show(name)` now and after each change, for as long as `el` is there. */
export function namesAgent(el, show) {
  el.setAttribute("data-names-agent", "");
  el.addEventListener(CHANGED, () => show(name));
  show(name);
}

/** Loads the name for whoever signs in; shell.js calls this once. */
export function followAgentName(authFetch) {
  async function load() {
    if (!sessionStorage.getItem("ts.user_id")) return;
    const mine = ++asked;
    try {
      const res = await authFetch(ADDRESS);
      const data = res.ok ? await res.json() : null;
      if (data && mine === asked) setAgentName(data.name);
    } catch {
      // The page is as good without it.
    }
  }
  // For the classic scripts: the settings and the start page.
  window.TS_AGENT = { name: agentName, set: setAgentName, names: namesAgent };
  window.addEventListener("pebble:rights", load);
  window.addEventListener("pebble:signed-out", () => setAgentName(""));
  // Changed in an app or another browser meanwhile.
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) load();
  });
  load(); // the rights may have come before this page listened
}
