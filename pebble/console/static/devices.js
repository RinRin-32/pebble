"use strict";
/* Devices tab: the user's own Macs and phones connected to pebble.
   A disconnected device stays out until it is allowed again. */
(function () {
  const CAN = {
    computer: "use apps",
    calendar: "calendar",
    reminders: "reminders",
  };

  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text) node.textContent = text;
    return node;
  }

  function note(device) {
    if (!device.connected) return "Disconnected";
    if (!device.enabled) return "Connected, switched off on the device";
    const can = device.capabilities.map((c) => CAN[c] || c).join(", ");
    return can ? "Connected: " + can : "Connected";
  }

  function row(device) {
    const r = el("div", "settings-row");
    const left = el("div", "settings-label-col");
    left.append(el("div", "settings-label", device.name));
    const action = device.connected ? "disconnect" : "allow";
    const label = device.connected ? "Disconnect" : "Allow again";
    const btn = el("button", "admin-btn-action", label);
    btn.type = "button";
    btn.setAttribute("aria-label", label + ": " + device.name);
    btn.addEventListener("click", () => {
      btn.disabled = true;
      authFetch(
        "/v1/api/devices/" +
          encodeURIComponent(device.device_id) +
          "/" +
          action,
        { method: "POST" },
      )
        .then((res) => {
          if (!res.ok) throw new Error("failed");
        })
        .catch(() => showToast("Could not change this device", "error"))
        .finally(loadDevices);
    });
    r.append(left, el("div", "settings-input", note(device)), btn);
    return r;
  }

  function loadDevices() {
    const root = document.getElementById("admin-devices-content");
    authFetch("/v1/api/devices")
      .then((res) => {
        if (!res.ok) throw new Error("load failed");
        return res.json();
      })
      .then(({ devices }) => {
        const empty = "No device is connected. Open the pebble app on it.";
        const rows = devices.map(row);
        root.replaceChildren(
          ...(rows.length ? rows : [el("div", "dashboard-empty", empty)]),
        );
      })
      .catch(() => {
        root.replaceChildren(
          el("div", "dashboard-empty", "Failed to load devices"),
        );
      });
  }

  window.loadDevices = loadDevices;
})();
