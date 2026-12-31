/* Shared theme toggle — turnstone design system
   Hook: window.onThemeChange(nextTheme) called after toggle */

function toggleTheme() {
  var next = document.documentElement.dataset.theme === "light" ? "" : "light";
  document.documentElement.dataset.theme = next;
  localStorage.setItem("turnstone_interface.theme", next || "dark");
  if (typeof window.onThemeChange === "function") window.onThemeChange(next);
}

/* "light", "dark", or "" for the same as the device */
function themeChoice() {
  // Check both keys for backwards compatibility (old key: "turnstone-theme")
  var stored =
    localStorage.getItem("turnstone_interface.theme") ||
    localStorage.getItem("turnstone-theme");
  return stored === "light" ? "light" : stored ? "dark" : "";
}

function setThemeChoice(choice) {
  localStorage.removeItem("turnstone-theme");
  if (choice) localStorage.setItem("turnstone_interface.theme", choice);
  else localStorage.removeItem("turnstone_interface.theme");
  applyTheme();
}

function applyTheme() {
  var choice = themeChoice();
  var light = choice ? choice === "light" : deviceIsLight.matches;
  document.documentElement.dataset.theme = light ? "light" : "";
}

var deviceIsLight = window.matchMedia("(prefers-color-scheme: light)");
deviceIsLight.addEventListener("change", applyTheme);
applyTheme();
