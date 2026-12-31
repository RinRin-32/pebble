"use strict";
/* Settings, Devices: the user's own Macs and phones connected to pebble.
   A disconnected device stays out until it is allowed again. */
(function () {
  const { card, row, button, note, ask } = window.SettingsUI;
  const CAN = {
    computer: "use apps",
    calendar: "calendar",
    reminders: "reminders",
    location: "location",
  };

  function describe(device) {
    if (!device.connected) return "Disconnected";
    if (!device.enabled) return "Connected, switched off on the device";
    const can = device.capabilities.map((c) => CAN[c] || c).join(", ");
    return can ? "Connected: " + can : "Connected";
  }

  function deviceRow(root, device) {
    const action = device.connected ? "disconnect" : "allow";
    const change = (b) => {
      b.disabled = true;
      ask(
        "/v1/api/devices/" +
          encodeURIComponent(device.device_id) +
          "/" +
          action,
        "POST",
      )
        .catch(() => showToast("Could not change this device", "error"))
        .finally(() => loadDevices(root));
    };
    return row(device.name, describe(device), [
      button(device.connected ? "Disconnect" : "Allow again", change, {
        name: device.name,
      }),
    ]);
  }

  function loadDevices(root) {
    ask("/v1/api/devices")
      .then(({ devices }) =>
        root.replaceChildren(
          devices.length
            ? card(...devices.map((d) => deviceRow(root, d)))
            : note("No device is connected. Open the pebble app on it."),
        ),
      )
      .catch(() => root.replaceChildren(note("Failed to load devices")));
  }

  window.loadDevices = loadDevices;
})();
