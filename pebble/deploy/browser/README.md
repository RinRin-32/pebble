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
A browser unused for 10 minutes is closed. Nothing is kept: no logins, cookies
or downloads.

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
  typing. Running scripts, downloads, uploads, and cookies are denied.

None of this stops a page from *telling* the agent to do something. That is why
clicks and typing wait for a person.
