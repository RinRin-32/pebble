# Devices

The pebble apps connect your Mac or iPhone to pebble, so that agents in your
chats can use it. The device decides what is possible; see the safety rules of
[pebble-macos](https://github.com/RinRin-32/pebble-macos/blob/main/docs/SAFETY.md).

## Use

1. Install the app, enter your pebble address and log in.
2. Switch computer use on in the app.
3. Ask for something in a chat. The agent gets the [`computer`](tools.md#computer)
   tool while a Mac is connected. If computer use is off there, or macOS does not
   allow it, the agent tells you what is missing. A device that shares its
   calendar or reminders brings the [`calendar`](tools.md#calendar) and
   [`reminders`](tools.md#reminders) tools, and a phone that shares its location
   the [`location`](tools.md#location) tool.

**Settings → Devices** in the console lists your devices. *Disconnect* keeps a
device out until you press *Allow again* or the console restarts.

## Who can use a device

- A device belongs to the user logged in on it.
- Only chats that user owns can reach it, and only in a turn the owner wrote
  themselves. The tool is gone when somebody else in a shared chat writes, and
  when a watch, a schedule or a coordinator session starts the turn. Also in the
  terminal: only the web and the apps can use devices.
- Only the owner can approve its calls; others can deny them, and do see the
  results: the text the agent gets, with labels and what stands in fields. They
  do not get the pictures in the [live window](tools.md#live-window).
- With several devices, the most recently active one that fits is used. The
  approval names it.
- For calendar and reminders a chat stays with the device it used before, and the
  agent is told of the others. When it looks on another one by name, the chat stays
  with that one from then on. An entry is only changed on the device it was listed
  on. If that one cannot be read now (locked, switched off, not open in front, just gone),
  only a look goes to the next one. A no of the person, Stop, or switching the access
  off during the look is final.
- If it is unclear whether a change was saved, adding something asks in Auto too: on
  another device for 10 minutes, on the same one until the agent has looked there. If
  the change was a new entry, the look has to show where it would be: that calendar or
  list, that day and time, or the open reminders, without a search word and with
  nothing left out. Your other chats ask as well, for 10 minutes. They do not know of it on
  another node or after a restart.

## Location

- The first look in a chat asks, in Ask and in Auto. The card says from which device,
  what the agent learns, and that the answer stays in the chat for everyone who can
  read it. Only the owner can approve it.
- After a yes this chat may look again on that device for a day, or until pebble
  restarts, the device is disconnected with *Disconnect*, or the owner logs out. The
  console keeps that itself and does not take the node's word for it.
- If that device cannot tell now, pebble tries the next one that shares its location and
  already has a yes in this chat. For one without, the agent can call again, and then the
  chat asks.
- With full access it does not ask, like looking into the calendar: the owner has
  switched on in person that this chat may act without them, and the tool still works
  only in a turn they wrote. Such a look is not a yes for later.
- Once a chat knows the position, a call to another tool with those coordinates in it
  (an address, a search, a message, a command) asks the owner each time, in Auto too.
  Rounded numbers count, to about 10 km. With full access it runs.
- Saving it as a memory or in the knowledge base asks as well, unless the memory is for
  this chat only. The card shows the text and who can read it.
- Another chat that finds the position is as careful with it: with `recall`, in a
  memory, the knowledge base, a skill, a list of tasks or the answer of a sub-agent, and
  a coordinator that reads a chat of its own.
- A chat keeps the positions it was told with its own data, so it stays as careful after it
  was compacted or loaded again. A copy takes them along and keeps them, also when the
  original is deleted. They go when the chat they are kept with is deleted.
- A chat that was told 1,000 positions is not compared any more: from then on each call to
  another tool that could take one along asks.
- The audit log says that a chat looked, on which device and why it could, never where.

What this does not cover: the name of a town, or names and addresses of places near
you; numbers that were encoded, taken apart or written to a file first; numbers with a
decimal comma, or degrees with minutes; and a position the chat did not get from a tool,
as in a memory that pebble put into the chat by itself, or a message from a coordinator.
In what these tools say, only two numbers next to each other with at least three decimals count. What the
agent sends to a website with your yes is in that call's own records, like any address.

## Approving on the Mac

A Mac app that can ask with Touch ID judges every step of the `computer` tool
too, and the stricter side wins:

- **Sensitive** (sending, buying, deleting, signing in, anything that cannot be
  placed): the Mac asks with Touch ID, every time. The chat does not ask as well,
  it shows "Waiting for Touch ID". Away from the Mac these steps cannot be done.
- **Routine**: depends on the chat and on how the app is set on the Mac.

| Chat | App is Allowed | App works on its own |
|---|---|---|
| Ask | asked in the chat | runs |
| Auto | what the Mac calls safe for Auto runs, the rest is asked | runs |
| Full access | runs | runs |

"Runs" needs a sure judge in Ask and Auto; otherwise you are asked. Safe for Auto
is a small part: scrolling, tabs, search, Calculator, typing into Notes. The app
decides that, see
[APPROVALS.md](https://github.com/RinRin-32/pebble-macos/blob/main/docs/APPROVALS.md).
If it changes its mind before the step arrives, you are asked. Without Touch ID
in the app, every step is asked in the chat, with full access too.

A list of steps is asked as a whole, except with full access. In Auto, new events and
reminders may be added without asking; changing, completing and deleting is asked.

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
is not in the log. For a step that runs without being asked about, the console looks
up how the chat is set and what the app itself last said about this step; the log
says which it was (`approved`). A list of steps leaves one grant for each step, tied to the
app, the window and the role and name of its target. The console finds the target
itself, in the window the device sent last. What is left when the list stops is
taken back.

What this does not cover: somebody with the JWT secret can log in as any user and
approve in their name, and somebody who controls a node can do the same. The
grant only stops somebody who has just a service token. Looking needs no grant,
so with a service token one can also see the windows of apps the owner allowed,
and shared calendars and reminders. The location does need
a yes, see [above](#location). Looking at a window, a calendar or reminders is in
the audit log too (`device.look`). The rules of the app on the device hold in every case.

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
