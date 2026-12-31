# Browser for agents

Sandboxed Chromium for the `browser` tool, driven by
[agent-browser](https://github.com/vercel-labs/agent-browser) (Apache-2.0).

```bash
docker compose --profile browser up -d --build browser browser-gateway
```

Set `PEBBLE_BROWSER_TOKEN` in `.env` first (`openssl rand -hex 32`; `run.sh`
does it for new installations). The nodes send it with every call, and commands
of agents do not get it. Without it the browser works, but any program on a node
can use it too, and nobody can take it over.

Then set **Settings → tools → browser_url** to `http://browser-gateway:8000`.

| Variable | Default | |
|---|---|---|
| `BROWSER_MAX_SESSIONS` | `1` | Browsers open at once. Each takes 300 MB or more; the container stops at 2 GB. |

With all browsers taken, a chat may take over one that was idle for 2 minutes.
A browser unused for 10 minutes is closed, and
one that was left running without a chat is ended after about a minute. Nothing is kept, unless a person
switched on [saved logins](#saved-logins).

## Watching it

The chat shows the page live beside the conversation. Pictures go from the
container through the gateway, a node and the console to the page:
`WS /v1/{session}/watch` here, `/v1/api/workstreams/{ws_id}/browser` on a node.

- Everyone who may read the chat may watch, nobody else; with saved logins in
  the browser, only the chat's owner. Login and access are
  checked when a view opens and again every 2 minutes.
- Viewers get JPEG frames, the address, the title and where the agent clicked.
  agent-browser's stream also carries every command with its text; that never
  leaves the container.
- Frames are sent only while someone looks and the page changes, at most 5 a
  second, each after the last one was drawn. Watching does not keep a browser
  open.
- At most 8 views per person on a node, 16 per browser and 64 in total. Views of
  a closed browser take no place in the total.
- The last picture stays in the viewer's own page until it is reloaded.

## Taking over

The chat's owner can press **Take over** and use the page with mouse, keyboard
or touch, for a login or a captcha, and **Hand back** when done.

- The agent's calls wait up to 30 seconds, then answer that a person is using
  the browser. Afterwards it has to look again before it can click or type, and
  what was approved before does not run any more.
- Other people who can read the chat see no pictures meanwhile. After the
  hand-back they see the page again as it is then: address, title and pictures.
- A window that a page opens, such as a sign-in, comes to the front, and the
  page before it is back when it closes. **Other window** switches between them.
- After 5 minutes without input the browser is handed back by itself.
- What was typed is not logged. The container remembers it until the browser is
  closed, to take it out of what the agent reads: fields come without their
  contents, and typed text of 4 characters or more is replaced by `•••` in the
  page's text, labels, title and address. A page that shows it in another form,
  or cut into pieces, can still give it away.

## Saved logins

Off until a person switches them on for themselves under **Settings → Browser
logins** in the console. The page lists their saved sites, each with **Forget**. It needs
`PEBBLE_SECRET_KEY` on the console and the nodes.

- To save one: **Take over**, log in, **Hand back**. Saved are the `https` sites
  its owner typed on while they had the browser. Other sites that look signed in,
  such as the one behind "Sign in with ...", are listed after the hand-back, to
  tick or not. Only cookies of saved sites are kept; the rest of the browser's
  profile is still thrown away, downloads included.
- Switched on while a browser is open, it counts for that one too, as long as no
  site is saved yet. Later it counts from the next browser. While a person uses a
  browser that keeps no logins, the live window says so.
- They are used only in chats the person has to themselves, and only in turns
  they started: not where somebody else wrote, nor in a project others can see,
  nor by watches, schedules or coordinators. If one of those uses the chat's
  browser, the browser with the logins is closed first.
- With any site saved, opening an address asks the owner or follows "Always" and
  full access; Auto never decides it alone.
- On a saved site every click and all typing asks the chat's owner, whatever is
  set to approve by itself, "Always" and full access included. Opening and
  reading pages follows the usual rules, so an agent can read there what the
  person can. What it reads becomes part of the chat.
- One file per person on the volume `browser-logins`, which only `browser`
  mounts, encrypted. The key is made from `PEBBLE_SECRET_KEY` and sent along
  with each call, never stored here. With a new `PEBBLE_SECRET_KEY` everybody
  has to log in again.
- One person's logins are open in one browser at a time.
- The check looks at the page's own address. A page of another site that shows a
  saved site inside a frame does not count as that site.
- Any page can send the browser on to a saved site, which then sees the login.
  This is not stopped, because ordinary sign-ins work the same way.
- Files of deleted users are deleted, and those unused for 6 months.

## What keeps it shut in

- **Network.** `browser` is only on `browser-net`, which has no route out.
  `browser-gateway` lets it reach ports 80 and 443 of public addresses. It
  resolves names itself and connects to the address it checked, so a public
  name for a private address does not help.
- **Chromium's own sandbox** is on. agent-browser switches it off inside
  containers; `chromium-sandboxed` takes that flag out again, and the server
  refuses to work if it ever finds a Chromium without it. This needs user
  namespaces, which `seccomp.json` allows on top of Docker's default profile.
- **Container.** No capabilities, read-only, not root.
- **Windows.** `tab_switch` in `policy.json` is for the server alone, to bring an
  open window to the front while a person uses the browser. Agents have no action
  for it. Closing and listing windows is denied; opening one is part of
  `navigate`, and the server never does it.
- **Commands.** `policy.json` allows moving around, reading, clicking and
  typing. Running scripts, downloads, uploads, and cookies are denied. For saved
  logins the server itself reads and sets cookies, past agent-browser.

None of this stops a page from *telling* the agent to do something. That is why
clicks and typing wait for a person.
