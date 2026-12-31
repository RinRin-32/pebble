# Browser for agents

Sandboxed Chromium for the `browser` tool, driven by
[agent-browser](https://github.com/vercel-labs/agent-browser) (Apache-2.0).

```bash
docker compose --profile browser up -d --build browser browser-gateway
```

Then set **Settings → tools → browser_url** to `http://browser-gateway:8000`.

| Variable | Default | |
|---|---|---|
| `BROWSER_MAX_SESSIONS` | `1` | Browsers open at once. Each takes 300 MB or more; the container stops at 2 GB. |

With all browsers taken, a chat may take over one that was idle for 2 minutes.
A browser unused for 10 minutes is closed. Nothing is kept, unless a person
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
  the browser. Afterwards it has to look again before it can click.
- Other people who can read the chat see no pictures meanwhile.
- After 5 minutes without input the browser is handed back by itself.
- What was typed is not logged. The container remembers it until the browser is
  closed, to take it out of what the agent reads: fields come without their
  contents, and typed text of 4 characters or more is replaced by `•••` in the
  page's text, labels, title and address. A page that shows it in another form,
  or cut into pieces, can still give it away.

## Saved logins

Off until a person switches them on for themselves under **System → Browser
logins** in the console. The page lists their saved sites, each with **Forget**. It needs
`PEBBLE_SECRET_KEY` on the console and the nodes.

- To save one: **Take over**, log in, **Hand back**. A site is saved when its
  owner typed something while they had the browser. Only cookies of saved sites
  are kept; the rest of the browser's profile is still thrown away.
- They are used only in chats the person has to themselves: not where somebody
  else wrote, nor in a project others can see. When a chat becomes shared, the
  browser with the logins is closed.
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
- **Commands.** `policy.json` allows moving around, reading, clicking and
  typing. Running scripts, downloads, uploads, and cookies are denied. For saved
  logins the server itself reads and sets cookies, past agent-browser.

None of this stops a page from *telling* the agent to do something. That is why
clicks and typing wait for a person.
