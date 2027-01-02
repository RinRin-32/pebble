# Auto-approval and full access

Every tool call a model makes passes one gate,
`SessionUIBase.approve_tools` in
[`session_ui_base.py`](../pebble/core/session_ui_base.py). The gate either
approves the call without asking anyone, or it shows an approval card and
waits for a person. This page covers every way a call can be approved without
a person. Two of them are chosen per chat, at the message box: **Auto** and
**full access**.

When a call is approved without a person, it is tagged with an
`auto_approve_reason`. The console shows that reason as a pill next to the
tool name (`auto: <reason>`). The same reason is recorded in the
`tool.auto_approved` audit row and in the workstream's dashboard ring buffer.
The tag is never left blank, so an auto-approved call always says what cleared
it.

---

## The reasons

The gate checks these in order. The first one that clears a batch decides the
reason.

| Reason | What cleared the call | Set when | Lives in |
|--------|-----------------------|----------|----------|
| `policy` | An admin `tool_policies` row with `action='allow'` matched the tool. A `deny` row matching the same tool refuses it instead, and wins over everything below. | An admin edits tool policies | Database, read on every batch |
| `skill` | The tool is in the skill template's `allowed_tools`. | The workstream is created from that skill | Memory (`ui.auto_approve_tools`) |
| `always` | Someone clicked **Approve + Always** on this tool earlier in this session. | At runtime, per tool | Memory |
| `auto_approve_tools` | The tool is in `auto_approve_tools`, but no source was recorded for it (legacy writers, CLI `/always`). | Varies | Memory |
| `blanket` | The workstream-level `auto_approve` flag is on. | Creation only: the `--skip-permissions` server flag, `tools.skip_permissions`, a skill with `auto_approve`, the create request's `auto_approve`, or watch restore | Memory (`ui.auto_approve`), never persisted |
| `full_access` | An operator **armed** this workstream. | At runtime, by a person holding the `full_access` capability | Database (`workstream_config`), read on every batch |
| `auto_mode` | The chat is on **Auto**, and the judge found the whole batch harmless. | At runtime, by the owner | Database (`workstream_config`), read on every batch |
| `smart_approval` | The chat has no choice of its own, Smart Approvals is on and the LLM judge recommended `approve` with confidence at or above `judge.confidence_threshold`. | Settings (`judge.smart_approvals`) | Settings, pushed on each turn |
| `on_device` | Nothing here: the owner's Mac asks with Touch ID before it acts. See [devices](devices.md). | The Mac app or pebble calls the step sensitive | The call itself |

`policy`, `skill`, `always` and `auto_approve_tools` clear individual tools.
`blanket` and `full_access` clear **whatever is still pending**, whatever the
tool is. `auto_mode` and `smart_approval` are the last automatic step before a
person is asked. They are skipped when `blanket` or `full_access` has already
decided.

---

## Whose turn it is

What was allowed beforehand counts for the owner of the chat: `skill`, `always`,
`blanket` and `full_access` apply only in turns the owner wrote. "Always" clicked by
somebody else with the right to approve counts for that person's own turns, and
never for the owner's or for turns that nobody wrote. If somebody else
writes in the chat, each call that needs approval shows its card. The same holds
for a turn that nobody wrote, such as a watch, in a chat where somebody else ever
wrote, and for somebody else's message that is sent again. A chat where only the
owner writes works as always, schedules and watches included.

- **A coordinator's trust** (sending to its own children without asking) counts only in
  the owner's turns too.
- **Auto** has the same idea built in: it goes by the owner's own words.
- **Not affected:** tool policies, Smart Approvals, and a server started with
  `--skip-permissions` (or `tools.skip_permissions`), since they hold for everybody.
- **Discord and Slack:** the chats they make belong to the bots, so their own list
  of allowed tools holds for everybody who writes there through the bot.

The rule is `_owners_turn` in [`session.py`](../pebble/core/session.py).

---

## The choice at the message box: Ask, Auto, Full access

| Choice | What happens |
|---|---|
| **Ask** | Every call that needs approval asks you, also when Smart Approvals is on for the server. Except for apps on your Mac that you let work on their own, see [devices](devices.md). |
| **Auto** | Calls the judge finds harmless run. Everything else asks you. |
| **Full access** | Nothing asks, see below. Offered only to holders of the capability. |

A chat nobody chose for follows the server's setting: Smart Approvals if it is
on, else Ask. You set what your own new chats start with in the console under
**Approvals** (Ask or Auto, never full access). It applies to chats you create
yourself, not to those a coordinator or a service creates for you.

You can switch at any time. If you switch to Auto while a card waits, the judge
looks at the call again, by the rules below, and the card closes if it is
harmless. Turning full access off never leads back to Auto by itself. An earlier
Ask stays.

### When a call runs in Auto

All of this has to be true for every call of the batch:

- The judge recommends `approve`, with at least `judge.confidence_threshold`, and
  the risk is not high.
- The fixed rules (the heuristic tier) do not see a high risk either.
- The judge saw the whole call. If something was cut off, or the arguments
  cannot be read, you are asked.
- The tool does not insist on a person, see "routine" below.
- It is not one of the calls that always ask, see the next section.

A judge that is off, fails, or takes too long means you are asked. `deny`
policies still refuse, and the budget question always asks.

### What always asks in Auto

Whatever the judge says, you are asked about the usual spelling of these commands:

- reading or sending key and login files: `~/.ssh`, `.env`, tokens, keychains,
  browser profiles
- sending files or data out: `curl -F`, `-d` or `-T`, `scp`, `rsync` to another
  computer, `nc` and the like, and `gh` commands that change something
- `git push` and `publish_work`
- opening an address (`browser`, `web_fetch`) that is long or carries unusual data,
  such as a key, a phone number in its usual form or a mail address. Ordinary links,
  papers and code do not ask
- opening more than 10 addresses of one site in one turn, except on a few large ones
  such as Wikipedia, GitHub or arXiv. After a yes it counts from the start
- opening an address in the browser after you took it over, or after something was
  typed into a page, until it is closed
- writing into `.git/hooks`, and git settings that run a command (`alias`,
  `core.sshCommand` and similar)
- anything on pebble's own database, settings or files
- opening a page in a browser that has your saved logins
- a call with more than 10,000 characters

Scripts a command starts directly (`bash x.sh`, `./x.sh`) are shown to the judge
whole, and the rules above apply to what is in them. If pebble notices that it
cannot show one, or that it changed since, it asks.

**This is a floor, not a promise.** It reads the text of a call. Not covered:

- other ways to write the same command, with quotes or variables
- code inside `python -c` and the like
- in an address: plain words, or something sent in pieces, also as names of
  subdomains. Only the count for each site slows that down
- what a program loads by itself: git hooks that are there already, `make`,
  `npm run`, `pytest` and other launchers
- tools that never ask, such as `read_file`

For those there is only the judge, or for the last, nobody. In doubt it asks, so
some harmless commands will ask too. The rules are in
[`auto_floor.py`](../pebble/core/auto_floor.py).

### Sub-agents

What a sub-agent (`task_agent`) writes or runs goes through the same gate. Its web
searches and `web_fetch` do not, so that research does not ask all the time. In a chat on
**Ask** or **Auto**, these ask all the same:

- an address that is long or carries unusual data, and more than 10 addresses of one site
  in one turn, as above. They count together for the chat and its sub-agents
- a search with such data in it, or with more than 300 characters

Words alone do not ask here, unlike in the chat itself: a sub-agent may search for
"session cookies". Full access does not ask.

A `deny` rule of an admin holds for sub-agents too.

If a watch, a schedule or a coordinator started the turn, nobody is there to answer.
Such a call of a sub-agent is then refused at once, and the model is told to go on
without it: a scheduled chat gets at most 10 pages of one site in a turn from its
sub-agents, except of the large ones. In the terminal it asks. The same happens in a Discord or Slack chat that was loaded again, after a
restart for example: pebble no longer knows then that people write there.

### What the judge sees

Text from a web page or a file could try to talk the judge into a yes. So in
Auto it does not see any: only what you typed, the earlier calls (names and
arguments), and the call itself with the scripts it runs. It gets no tool results, no attachments, no
messages pebble wrote itself, and nothing the model said. It cannot read files
either. For a sub-agent it sees what you said in the chat, not the task the
model wrote.

"You" is the owner, writing in person. Messages from a coordinator, a schedule,
another person in a shared chat, or Discord and Slack do not count, and neither do
messages from before this version. The same goes for text sent along with an
approval, and for a retry of a message you did not write. In a chat where you have
not written anything, Auto asks. It also asks while your newest message has
something the judge cannot see: a recording, a picture or another file, or text
sent together with somebody else's.

**Limits.** The arguments of a call are written by a model that may have read a
hostile page, and the judge has to see those. It is told to treat them as data,
and the fixed rules do not depend on it, but this is not proof against every
trick. Smart Approvals (the server's setting) works as before: that judge
does see tool results.

### Who may switch

| To | Who |
|---|---|
| Ask | The owner, or a holder of `full_access` |
| Auto | The owner in person. No capability needed |
| Full access | The owner in person, with the `full_access` capability |

"In person" excludes tokens minted for a coordinator and service logins, so no
model can switch its own chat. Each change is in the audit log as
`workstream.approval_mode.set`, the personal default as
`user.approval_mode_default.set`. If the choice cannot be read, the chat asks.

### For tools: "routine, may run in Auto"

A tool that always asks a person (`human_only` or `every_time` on its item) keeps
asking in Auto. If one of its calls is routine, its `_prepare_…` method can say
so with `"routine": True` on the item. The judge still decides. The rule is in
one place, `may_run_in_auto` in
[`approval_mode.py`](../pebble/core/approval_mode.py). Used for steps on
the owner's Mac and for new calendar entries, see [devices](devices.md).

---

## Who may start a chat that never asks

Creating a chat with `auto_approve` needs the `full_access` capability ("Turn on
full access" under Settings, Users, Extra rights). Without it the answer is `403`
with that right in the text, and no chat is created. The full administration does
not include it, but can give it, also to oneself.

- It is about the person: the owner of the chat, for a schedule the person who
  made it, for Discord and Slack the person who writes. A service that names
  nobody has no right.
- **Schedules** with `auto_approve` are checked when they are saved and at each
  run. If the maker does not have the right, the run is not started, the list of
  runs says why, and the list of schedules marks it.
- **Discord and Slack** with `--auto-approve`: it counts only while the person who
  wrote last has the right. For others the bot shows the approval card and says
  why. The bot answers each approval itself; the chat on the node never gets
  `auto_approve`. Only an account the person linked themselves counts, not the one
  of a whole Discord server (`/global-link`). After a restart of the gateway it asks
  until somebody writes again.
- Not covered, since they do not come from who creates the chat: the server's
  `--skip-permissions` and `tools.skip_permissions` (switching that one on needs the
  full administration), a skill with `auto_approve`,
  tool policies, and a chat that pebble reopens for a watch.

The switch is `tools.auto_approve_requires_full_access` in the server settings, on
by default and for all of pebble. It counts at once. Switching it off needs the
full administration, and each change is in the audit log. Off means: everybody who
may create chats may create one that never asks.

The right is asked for when the chat is created. Taking it away later does not
change a chat that is running with `auto_approve`; close it.

## Full access, and how it differs from blanket

`blanket` already existed. Full access was added alongside
it as a separate mode, because what `blanket` cannot do is exactly what an
unattended session needs.

| | `blanket` (`auto_approve`) | `full_access` |
|---|---|---|
| Who turns it on | Whoever creates the session, with the `full_access` capability, or the server operator | A person holding the `full_access` capability, on a session they own |
| When | At creation only | At any time, on a live session |
| Can be turned off at runtime | No | Yes, by the owner or any `full_access` holder |
| Stored | Memory only. A restart forgets it unless the creation path sets it again. | `workstream_config` (`full_access`, `full_access_by`, `full_access_at`). It survives a restart. |
| Audited when turned on/off | No | Yes: `workstream.full_access.arm` / `.disarm`, with the actor |
| Re-checks the grant | No | Yes. Every batch checks that the user who armed it still holds `full_access`. |
| Drains a card already waiting | No | Yes, within about two seconds |
| Clears `__budget_override__` | **No** | **No** |
| Overrides a `deny` policy | No | No |
| Reason on the pill | `blanket` | `full_access`, styled as danger |

If a session has both, `blanket` wins and the call is tagged `blanket`. The
full-access row is not even read in that case. Behaviour for every existing
`auto_approve` session is unchanged.

### What full access does NOT bypass

- **`__budget_override__`.** When a skill's token budget runs out, the session
  injects this synthetic item so that a person decides whether to spend past
  the cap. A batch that contains it waits for a person, armed or not, and the
  waiting gate does not poll for full access. An unattended session is the one
  most likely to run past a cap without anyone noticing, so this is the wrong
  check to waive.
- **A `deny` tool policy.** Policy is evaluated before anything else.
- **Turns of other people**, see [above](#whose-turn-it-is).
- **Other workstreams.** Arming a coordinator does not arm its children. Each
  workstream is armed on its own `ws_id`.
- **Clicks and typing on your devices**, unless the Mac asks with Touch ID for
  whatever is not routine. See [devices](devices.md).
- **Tool errors, output guards, the judge's verdicts.** Full access answers
  only one question, "may this run without asking?" Everything that happens
  around a tool call still happens, and the judge still records a verdict.
  By default that verdict is heuristic only. The LLM judge can't change what
  happens to an armed or blanket batch, and on a shared local model it would
  compete with the session's own main loop. Set
  `judge.llm_when_auto_approved` to run the LLM tier anyway.

### Dispatched coding agents

`dispatch_agent` runs a coding-agent CLI headless, so nobody can answer that
CLI's own permission prompts. Under Claude Code's `acceptEdits` mode every
shell command is refused, and the agent can write code but never run it or
its tests. When the dispatching workstream is armed, it is checked once per
dispatch and treated as not armed on any error. While armed, Claude Code is
started with `--permission-mode auto`, where Claude Code's safety classifier
lets routine commands through and still blocks risky ones. It is never
started with `bypassPermissions`. Unarmed workstreams keep `acceptEdits`.

---

## Propagation: when arming and disarming take effect

The armed state has **one copy**: the `workstream_config` row in the shared
database. The gate reads it at the moment it decides a batch. It is read only
when something would otherwise prompt and `blanket` has not already decided.
Nothing is cached on the UI object or the `ChatSession`.

- **Arm → the next tool batch.** The next batch that would have prompted is
  approved instead. The arming call does not have to reach the node: the
  console and edge routes write the shared row, and the node reads it.
- **Arm while a card is already waiting → within about two seconds.** A gate
  parked on an approval card re-reads the row every
  `_FULL_ACCESS_POLL_SECONDS` (2s). Once the row says armed, the gate resolves
  its own card as approved, tags the calls `full_access` and records them.
  This is the case that motivated the feature: an approval that would
  otherwise sit for an hour and then be denied.
- **Disarm → the next tool batch after the write commits.** There is no
  in-memory flag to drain, so nothing can keep approving on a stale copy.
  `test_disarm_stops_auto_approval_on_the_very_next_batch` pins this.
- **Not recalled:** a batch the gate approved *before* the disarm committed.
  That batch has already been decided and its tools may already be running.
  Disarming does not cancel a running turn; use Stop for that.

The extra cost: one indexed read per batch that would have prompted, plus one
read per two seconds per waiting card. Sessions that are never armed pay only
the first.

---

## Who may arm, disarm and see it

The rule is one function, `full_access.authorize()`, and the node, console and
edge surfaces all call it.

| Action | Requires |
|--------|----------|
| **Arm** | `write` scope, **and** the `full_access` capability, **and** ownership of the workstream. Refused for coordinator-minted tokens. |
| **Disarm** | `write` scope, **and** ownership **or** the `full_access` capability |
| **See the state** | `read` scope (console/node). On the edge API, `write` + `full_access`. |

Why it is gated this way:

- **Sending a message is not arming.** `write` lets a token talk to a session.
  If `write` were enough to arm, the next message could switch the approval
  gate off and then do anything without anyone being asked. `full_access` is a
  separate capability, off by default. An admin grants it per user under
  *Users → Capabilities → Arm full access*.
- **Only the owner arms.** Holding the capability does not let you arm
  someone else's session.
- **A model cannot arm.** A coordinator driving a child session on its owner's
  behalf carries the owner's identity and scopes. Tokens it mints are refused
  for arming, so a model cannot unlock its own gate.
- **Disarming is easier than arming.** An owner whose capability was revoked
  can still turn their own session off. Any `full_access` holder can stop a
  session they did not arm.
- **Fails closed.** `can_grant_full_access` returns `False` for an empty user
  or for any storage error, the same as `can_publish_skills`. The gate treats
  an unreadable row, a value other than exactly `"1"`, a missing armer, or an
  armer without the capability as **not armed**. Any doubt means a person is
  asked.

---

## How to see it

- **The armed banner.** Every chat page, the coordinator included, shows a
  danger-styled bar at the top when the session is armed. It names who armed it
  and when, and has a **Turn off** button. The page
  re-reads the state from the node every time its event stream connects, so a
  page reload shows the stored state instead of losing it. It also polls every
  15 seconds, because the session can be armed from another tab, the console
  API or an edge client.
- **"Unknown" is shown, not hidden.** If the state cannot be read, the bar says
  so in the same danger styling. A session that may be approving its own calls
  must never look like one that is not.
- **Suspended.** If the armer lost the capability, the bar says the session is
  armed but suspended and that calls are asking again.
- **Per call.** Each call that full access cleared carries an
  `auto: full_access` pill, styled as danger.
- **Audit.** Look for `workstream.full_access.arm` and
  `workstream.full_access.disarm` (actor, `surface`: node / console / edge,
  `was_armed`). The calls themselves appear under `tool.auto_approved` with
  `reason: "full_access"`.
- **API.** `GET /v1/api/workstreams/{ws_id}/full-access` (node),
  `GET /v1/api/route/workstreams/{ws_id}/full-access` (console), or
  `GET /v1/api/edge/capabilities?ws_id=...` (edge). See
  [api-reference.md](api-reference.md).

## How to revoke it

- **One session:** click **Turn off** in the banner, choose Ask or Auto, or
  `POST .../full-access {"armed": false}`, or
  `POST /v1/api/edge/sessions/disarm-full-access`. The console route works even
  when the owning node is down, because it writes the shared row directly.
- **Everything one user armed:** remove their `full_access` capability. Their
  armed sessions stop at their next tool batch and show as suspended.
- **Mid-turn:** disarming does not stop calls that were already approved. Press
  Stop to cancel the turn.

---

## Failure modes

| Failure | What happens |
|---------|--------------|
| Database unreachable while the gate decides | Not armed. The batch prompts. |
| Database unreachable while a card waits | The poll reads "not armed" and the card keeps waiting for a person or the timeout. |
| Disarm write fails | `503`, `"... was NOT recorded ... may still be armed; retry the disarm."` It is not audited as a disarm. The page says **NOT changed** and re-reads the state. |
| Arm write fails | `503`, `"... NOT recorded ... Nothing changed."` |
| Write commits but the confirming read fails | `503`, `"... was recorded, but the new state could not be re-read"`. A guessed success is never reported. |
| Capability table unreadable | Arming is refused (`403`, `missing_capability`). The gate treats the session as not armed. |
| Armer's capability revoked | The gate stops approving at the next batch. Status shows `suspended: true`. |
| Status unreadable | `503` from the API. The pane shows "state could not be read" in danger styling. |
| Session armed, then the node restarts | Still armed. The row is in the database, and a fresh session reads it on its first batch. |

## What this is not

- **Not a replacement for `--skip-permissions`.** That flag exists for local
  and dev setups and turns `blanket` on for every session on a node. Full
  access is per session, named, audited and revocable.
- **Not a sandbox.** Full access removes the person from the loop. It does not
  make the tools any safer. Use it when you would have approved everything the
  session is about to do.
