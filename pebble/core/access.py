"""Per-user access enforcement for model aliases and personas.

An operator sets a user's *authority* in the console — which model aliases and
which personas that user may use.  Because Discord activity acts as the linked
user (member ``/link`` first, else guild ``/global-link``), the same rules apply
whether the user is on the web console or driving the bot.

Semantics (deliberately backward-compatible):

- **Empty allow-list == unrestricted.**  A user with zero rows in
  ``user_allowed_models`` / ``user_allowed_personas`` may use anything.  Limits
  only take effect once an operator adds at least one entry.
- **The kind's default persona is always permitted**, regardless of the persona
  allow-list, so ``/orchestrate`` (coordinator → ``orchestrator``) and the
  interactive default never get blocked out from under a restricted user.
- **Model coercion:** when a restricted user does not name a model, we use the
  system default if it is permitted, else the first permitted alias.  An
  *explicit* disallowed model request hard-fails so the limit is visible.

These helpers take the storage object as a parameter (never a module global) so
they are trivially unit-testable with a fake.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Protocol

from pebble.core.log import get_logger

if TYPE_CHECKING:
    from collections.abc import Callable

log = get_logger(__name__)

#: Capability gating whether a user may run a coding agent at all.
CAPABILITY_CODE_DISPATCH = "code_dispatch"

#: Capability gating use of the INSTANCE push token.  A user pushing with
#: their own linked GitHub credential needs no grant — they are spending their
#: own access, and GitHub bounds it.  This one is for spending the operator's.
CAPABILITY_CODE_PUSH = "code_push"

#: Capability gating publishing a SKILL from an edge device.  Deliberately not
#: folded into the MCP ``write`` scope: writing a note records a claim someone
#: can read and disbelieve, while a skill is instructions an agent will follow
#: and that ``kb_skills_pull`` ships to other machines.  A token that may write
#: notes must not thereby be able to install behaviour.
CAPABILITY_SKILL_PUBLISH = "skill_publish"

#: Capability gating arming FULL ACCESS on a workstream — every later tool call
#: in it approved without a person.  Deliberately separate from ``write`` and
#: from ``tools.approve``: whoever can send a session a message must not be able
#: to turn its approval gate off, because the next message could then make it
#: do anything without anyone being asked.  See ``docs/auto-approve.md``.
CAPABILITY_FULL_ACCESS = "full_access"


class _AccessStore(Protocol):
    def list_user_allowed_models(self, user_id: str) -> list[str]: ...
    def list_user_allowed_personas(self, user_id: str) -> list[str]: ...
    def list_user_capabilities(self, user_id: str) -> list[str]: ...


def allowed_model_set(storage: _AccessStore, user_id: str) -> set[str]:
    """The user's allowed model aliases.  Empty set means unrestricted."""
    if not user_id:
        return set()
    return set(storage.list_user_allowed_models(user_id))


def allowed_persona_set(storage: _AccessStore, user_id: str) -> set[str]:
    """The user's allowed persona_ids.  Empty set means unrestricted."""
    if not user_id:
        return set()
    return set(storage.list_user_allowed_personas(user_id))


def resolve_allowed_model(
    storage: _AccessStore,
    user_id: str,
    requested_alias: str,
    default_alias: str,
    *,
    known_aliases: set[str] | None = None,
) -> tuple[str, str | None]:
    """Resolve the effective model alias for *user_id* under their allow-list.

    Returns ``(alias, error)``.  On success ``error`` is ``None``; on an
    explicit disallowed request ``alias`` is ``""`` and ``error`` is an
    operator-/user-facing message.

    - No user / empty allow-list → unrestricted: return ``requested_alias or
      default_alias`` unchanged.
    - Explicit ``requested_alias`` not in the allow-list → ``("", error)``.
    - No explicit request → ``default_alias`` if allowed, else the first allowed
      alias (intersected with ``known_aliases`` when provided so we never coerce
      to a since-removed alias).
    """
    allowed = allowed_model_set(storage, user_id)
    if not allowed:
        return (requested_alias or default_alias, None)

    if requested_alias:
        if requested_alias in allowed:
            return (requested_alias, None)
        return ("", f"model '{requested_alias}' is not permitted for this user")

    # No explicit request: keep the default if it's permitted, else coerce.
    if default_alias and default_alias in allowed:
        return (default_alias, None)
    usable = allowed & known_aliases if known_aliases else allowed
    if not usable:
        # Allow-list references only unknown/removed aliases — fail loudly
        # rather than silently falling back to a forbidden default.
        return ("", "no permitted model is available for this user")
    return (sorted(usable)[0], None)


def persona_allowed(
    storage: _AccessStore,
    user_id: str,
    persona_id: str,
    *,
    is_kind_default: bool = False,
) -> bool:
    """Whether *user_id* may use the persona identified by *persona_id*.

    ``is_kind_default`` should be ``bool(persona_row["is_default"])`` — the
    kind's default persona is always permitted so restricted users can still
    create interactive/coordinator workstreams.
    """
    if not user_id or is_kind_default:
        return True
    allowed = allowed_persona_set(storage, user_id)
    if not allowed:
        return True
    return persona_id in allowed


def model_alias_filter(storage: _AccessStore, user_id: str) -> Callable[[str], bool]:
    """Predicate ``(alias) -> bool`` for a user's allowed models.

    Suitable as the ``alias_filter`` argument to
    ``resolve_coordinator_alias``.  Returns an allow-all predicate when the user
    is unrestricted.
    """
    allowed = allowed_model_set(storage, user_id)
    if not allowed:
        return lambda _alias: True
    return lambda alias: alias in allowed


def is_kind_default_persona(persona_row: dict[str, Any] | None) -> bool:
    """True if *persona_row* is a kind default (``is_default`` truthy)."""
    return bool(persona_row and persona_row.get("is_default"))


def can_dispatch_code(storage: _AccessStore, user_id: str, *, require_grant: bool = False) -> bool:
    """Whether *user_id* may run a coding agent.

    This is a different question from which model they may pick: a dispatch
    spends the OPERATOR's credentials — a mounted Claude subscription, an
    OpenRouter key — not the caller's.  In a Discord server with
    ``/global-link`` that is every member of the server.

    ``require_grant`` mirrors ``agents.dispatch_requires_grant`` and defaults to
    False so that enabling this feature does not silently break a deployment
    that already dispatches.  With it off, everyone may dispatch, exactly as
    before; with it on, only holders of the capability may.  An unidentified
    caller (no user_id) is refused once enforcement is on, because "we do not
    know who this is" must not resolve to "allow".
    """
    if not require_grant:
        return True
    if not user_id:
        return False
    try:
        return CAPABILITY_CODE_DISPATCH in set(storage.list_user_capabilities(user_id))
    except Exception:
        # Fail CLOSED: if the grant cannot be read, spending someone else's
        # credentials is not the safe default.
        return False


def can_publish_skills(storage: _AccessStore, user_id: str) -> bool:
    """Whether *user_id* may publish a skill from an edge device.

    Off by default and fails CLOSED, like :func:`can_dispatch_code`: a storage
    hiccup must not read as a grant, because what is being granted here is the
    ability to put instructions in front of other sessions.
    """
    if not user_id:
        return False
    try:
        return CAPABILITY_SKILL_PUBLISH in set(storage.list_user_capabilities(user_id))
    except Exception:
        # Matches the neighbours: this module has no logger by design, and the
        # caller is the one with the context worth logging.
        return False


def can_grant_full_access(storage: _AccessStore, user_id: str) -> bool:
    """Whether *user_id* may arm full access on a workstream.

    Same shape as :func:`can_publish_skills`: off by default and fails CLOSED.
    A storage hiccup reading as a grant would switch off the approval gate
    for every session the caller can reach.  The gate re-asks this about
    whoever armed a session on every tool batch, so revoking the capability
    also disarms that user's sessions in effect.
    """
    if not user_id:
        return False
    try:
        return CAPABILITY_FULL_ACCESS in set(storage.list_user_capabilities(user_id))
    except Exception:
        return False


#: Whether a chat may only start with ``auto_approve`` for a holder of
#: ``full_access``.  On unless an administrator switched it off.
AUTO_APPROVE_SETTING = "tools.auto_approve_requires_full_access"

#: What somebody is told who may not delete a chat for good (``web_helpers.may_delete_chat``).
NOT_YOURS_TO_DELETE = "Only the owner of the chat or an administrator can delete it"

#: What somebody without the right is told.
NEEDS_FULL_ACCESS = (
    "A chat that approves every step by itself (auto_approve) needs the extra right "
    "“Turn on full access” (full_access)"
)


def may_auto_approve(storage: Any, user_id: str) -> bool:
    """Whether a chat of *user_id* may start with ``auto_approve``.

    Reads the setting from storage, not from a cache, so that switching it
    counts at once and on every node.  What cannot be read counts as on.
    """
    from pebble.core.settings_registry import deserialize_value

    try:
        row = storage.get_system_setting(AUTO_APPROVE_SETTING)
        if row is not None and deserialize_value(AUTO_APPROVE_SETTING, row["value"]) is False:
            return True
    except Exception:
        log.warning("access.auto_approve_setting_unreadable", exc_info=True)
    return can_grant_full_access(storage, user_id)


def can_use_instance_push(storage: _AccessStore, user_id: str) -> bool:
    """Whether *user_id* may push with the INSTANCE token.

    Unlike :func:`can_dispatch_code` this has no "off by default" switch: the
    instance token is the operator's credential, so using it is opt-in per
    user from the start.  A user with their own linked credential never
    reaches this check.
    """
    if not user_id:
        return False
    try:
        return CAPABILITY_CODE_PUSH in set(storage.list_user_capabilities(user_id))
    except Exception:
        return False


def is_own_account(
    storage: Any, person: str, *, username: str = "", channel_type: str = "", channel_id: str = ""
) -> bool:
    """Whether a message to *username*, or to this account on Discord or Slack, reaches
    only *person*, who may be ``""`` for nobody.  Raises if the database does not answer."""
    if username:
        return bool((storage.get_user_by_username(username) or {}).get("user_id") == person)
    link = storage.get_channel_user(channel_type, channel_id) or {}
    return bool(link.get("user_id") == person)
