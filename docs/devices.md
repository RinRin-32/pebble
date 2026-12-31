# Devices

The pebble apps connect your Mac or iPhone to pebble, so that agents in your
chats can use it. The device decides what is possible; see the safety rules of
[pebble-macos](https://github.com/RinRin-32/pebble-macos/blob/main/docs/SAFETY.md).

## Use

1. Install the app, enter your pebble address and log in.
2. Switch computer use on in the app.
3. Ask for something in a chat. The agent gets the [`computer`](tools.md#computer)
   tool while the device is connected and switched on. A device that shares its
   calendar or reminders brings the [`calendar`](tools.md#calendar) and
   [`reminders`](tools.md#reminders) tools.

**Settings → Devices** in the console lists your devices. *Disconnect* keeps a
device out until you press *Allow again* or the console restarts.

## Who can use a device

- A device belongs to the user logged in on it.
- Only chats that user owns can reach it, and only in a turn the owner wrote
  themselves. The tool is gone when somebody else in a shared chat writes, and
  when a watch, a schedule or a coordinator session starts the turn. Also in the
  terminal: only the web and the apps can use devices.
- Only the owner can approve its calls; others can deny them, and do see the
  results.
- With several devices, the most recently active one that fits is used. The
  approval names it.

## Approving on the Mac

A Mac app that can ask with Touch ID judges every step of the `computer` tool
too, and the stricter side wins:

- **Sensitive** (sending, buying, deleting, signing in, anything that cannot be
  placed): the Mac asks with Touch ID, every time. The chat does not ask as well,
  it shows "Waiting for Touch ID". Away from the Mac these steps cannot be done.
- **Routine**: asked in the chat every time. If you let the app work *on its
  own*, a step runs without asking when Smart Approvals is on and the judge is
  sure. Approve all, full access and policies that allow never do this.

All other tools keep the ordinary button.

## How it works

The app opens a WebSocket to the console, `/v1/api/devices/connect`, with its
login cookie. Messages are described in
[PROTOCOL.md](https://github.com/RinRin-32/pebble-macos/blob/main/docs/PROTOCOL.md).
A node asks the console with its service credentials and names the chat; the
console looks up the owner itself. The socket carries requests and results only:
nothing a device sends there can answer an approval.

Everything but looking, scrolling and listing apps also needs a grant. Approving in the chat leaves
one in the database, for exactly that step in that chat, good for one use within
10 minutes. The console uses it up before it passes the step on, and writes a row
to the audit log (`device.act`, or `device.refused` without a grant). Typed text
is not in the log.

What this does not cover: somebody with the JWT secret can log in as any user and
approve in their name, and somebody who controls a node can do the same. The
grant only stops somebody who has just a service token. Looking needs no grant,
so with a service token one can also see the windows of apps the owner allowed,
and shared calendars and reminders. Looking at a window is in the audit log too
(`device.look`). The rules of the app on the device hold in every case.

A request has a time limit that includes waiting for its turn. When it runs out
or the chat is stopped, a request that is still waiting is never sent, and one
that was sent is cancelled on the device.

- Connections with an `Origin` header are refused, so no web page can pose as a
  device.
- The login is checked every 30 seconds and before every request. When it has
  expired, the user is gone or an API token was revoked, the device is
  disconnected. Logging out disconnects all of the user's devices; those that are
  still logged in come back.
- At most 5 devices per user, 8 MB per message, 8 waiting requests per device.
  A connection that stops answering pings is closed.
- Devices are kept in the memory of the console, so there can be only one console.

| Close code | Meaning | The app should |
|---|---|---|
| 4000 | the same device connected again | stay closed |
| 4001 | the login ended | read the cookie again and reconnect |
| 4003 | disconnected by the owner | wait for the person |
| 4008 | too many devices | wait for the person |
