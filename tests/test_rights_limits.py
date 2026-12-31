"""Nobody gives or uses rights beyond their own, and somebody keeps the administration."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.routing import Route
from starlette.testclient import TestClient

from pebble.admin import _restore_admin_role
from pebble.console import server
from pebble.console.server import _FULL_ADMIN, _VALID_PERMISSIONS
from pebble.core.auth import AuthResult

if TYPE_CHECKING:
    from starlette.requests import Request
    from starlette.responses import Response

_ADMIN = _VALID_PERMISSIONS - {"model.skills.write"}  # as the built-in role
_USERS = "/admin/users/{user_id}"
_ROLES = "/admin/roles/{role_id}"
_PLAN = "/admin/schedules/{task_id}"


class _AsUser(BaseHTTPMiddleware):
    """Signs in who the header names, with the rights they have now."""

    async def dispatch(self, request: Request, call_next: Any) -> Response:
        user = request.headers["as-user"]
        rights = request.app.state.auth_storage.get_user_permissions(user)
        request.state.auth_result = AuthResult(
            user_id=user,
            scopes=frozenset({"service"} if user == "service" else {"approve"}),
            token_source="database",
            permissions=frozenset(rights),
        )
        return await call_next(request)


class _Site:
    """`people` has admin.users, `roles` has admin.roles, `ann` has everything."""

    def __init__(self, db: Any) -> None:
        self.db = db
        app = Starlette(
            routes=[
                Route(_USERS, server.admin_delete_user, methods=["DELETE"]),
                Route(_USERS + "/tokens", server.admin_create_token, methods=["POST"]),
                Route(_USERS + "/channels", server.admin_create_channel, methods=["POST"]),
                Route(_USERS + "/extra", server.admin_set_user_capabilities, methods=["PUT"]),
                Route(_USERS + "/roles", server.admin_assign_role, methods=["POST"]),
                Route(_USERS + "/roles/{role_id}", server.admin_unassign_role, methods=["DELETE"]),
                Route("/admin/schedules", server.admin_create_schedule, methods=["POST"]),
                Route(_PLAN, server.admin_update_schedule, methods=["PUT"]),
                Route(_PLAN, server.admin_delete_schedule, methods=["DELETE"]),
                Route("/admin/schedules", server.admin_list_schedules),
                Route("/admin/settings/{key:path}", server.admin_update_setting, methods=["PUT"]),
                Route(
                    "/admin/settings/{key:path}", server.admin_delete_setting, methods=["DELETE"]
                ),
                Route("/admin/roles", server.admin_create_role, methods=["POST"]),
                Route(_ROLES, server.admin_update_role, methods=["PUT"]),
                Route(_ROLES, server.admin_delete_role, methods=["DELETE"]),
                Route(_ROLES + "/overrides", server.admin_role_overrides, methods=["PUT"]),
            ],
            middleware=[Middleware(_AsUser)],
        )
        app.state.auth_storage = db
        self.client = TestClient(app)
        self.role("builtin-admin", _ADMIN, builtin=True)
        self.role("builtin-viewer", {"read"}, builtin=True)
        self.role("people", {"read", "admin.users"})
        self.role("roles", {"read", "admin.roles"})
        self.person("ann", "builtin-admin")
        self.person("people", "people")
        self.person("roles", "roles")
        self.person("vic", "builtin-viewer")

    def role(self, name: str, rights: Any, *, builtin: bool = False) -> None:
        self.db.create_role(name, name, name, ",".join(sorted(rights)), builtin=builtin, org_id="")

    def person(self, name: str, *roles: str) -> None:
        self.db.create_user(name, name, name, "hash")
        for role in roles:
            self.db.assign_role(name, role)

    def do(self, who: str, method: str, path: str, body: Any = None) -> int:
        headers = {"as-user": who}
        answer = self.client.request(method, "/admin/" + path, json=body, headers=headers)
        self.answer = answer.json()
        self.error = self.answer.get("error", "")
        return answer.status_code

    def rights(self, who: str) -> set[str]:
        return self.db.get_user_permissions(who)  # type: ignore[no-any-return]


@pytest.fixture
def site(db: Any) -> _Site:
    return _Site(db)


_CHAT = {"channel_type": "discord", "channel_user_id": "1"}


# ----- acting as somebody else -----
def test_no_token_for_somebody_with_more_rights(site: _Site) -> None:
    assert site.do("people", "POST", "users/ann/tokens", {}) == 403
    assert site.error == "This person may do more than you"
    assert site.db.list_api_tokens("ann") == []


def test_no_chat_account_for_somebody_with_more_rights(site: _Site) -> None:
    assert site.do("people", "POST", "users/ann/channels", _CHAT) == 403
    assert site.db.list_channel_users_by_user("ann") == []


@pytest.mark.parametrize("target", ["vic", "people"])
def test_tokens_and_chat_accounts_within_ones_rights(site: _Site, target: str) -> None:
    assert site.do("people", "POST", f"users/{target}/tokens", {}) == 200
    assert site.do("people", "POST", f"users/{target}/channels", _CHAT) == 200


def test_ones_own_token_also_after_ones_rights_grew(site: _Site) -> None:
    """The rights of a session may be older than the stored ones."""
    site.db.assign_role("people", "roles")
    site.client.app.state.auth_storage = _Older(site.db, {"read", "admin.users"})
    assert site.do("people", "POST", "users/people/tokens", {}) == 200


class _Older:
    """Storage whose first answer about rights, for the session, is an old one."""

    def __init__(self, db: Any, first: set[str]) -> None:
        self._db = db
        self._first = first
        self._asked = False

    def __getattr__(self, name: str) -> Any:
        return getattr(self._db, name)

    def get_user_permissions(self, user_id: str) -> set[str]:
        if self._asked:
            return self._db.get_user_permissions(user_id)  # type: ignore[no-any-return]
        self._asked = True
        return self._first


# ----- giving and taking rights -----
def test_a_new_role_has_only_rights_one_holds(site: _Site) -> None:
    more = {"name": "new", "permissions": "read,admin.settings"}
    assert site.do("roles", "POST", "roles", more) == 403
    assert "admin.settings" in site.error and site.db.get_role_by_name("new") is None
    assert site.do("roles", "POST", "roles", {"name": "new", "permissions": "read"}) == 200


def test_no_right_beyond_ones_own_into_or_out_of_a_role(site: _Site) -> None:
    site.role("other", {"read", "admin.settings"})
    for role, wanted in (("roles", "read,admin.roles,admin.users"), ("other", "read")):
        before = site.db.get_role(role)["permissions"]
        assert site.do("roles", "PUT", f"roles/{role}", {"permissions": wanted}) == 403
        assert site.db.get_role(role)["permissions"] == before


def test_a_refusal_names_at_most_three_rights(site: _Site) -> None:
    assert site.do("people", "POST", "users/vic/roles", {"role_id": "builtin-admin"}) == 403
    more = len(_ADMIN - {"read", "admin.users"}) - 3
    assert site.error.endswith(
        f"admin.audit, admin.cluster.inspect, admin.coordinator and {more} more"
    )


def test_a_role_with_more_rights_can_still_be_changed_in_ones_own(site: _Site) -> None:
    site.role("other", {"admin.settings"})
    wanted = {"permissions": "admin.settings,read", "display_name": "Other"}
    assert site.do("roles", "PUT", "roles/other", wanted) == 200


def test_no_right_beyond_ones_own_into_or_out_of_a_built_in_role(site: _Site) -> None:
    viewer = "roles/builtin-viewer/overrides"
    assert site.do("roles", "PUT", viewer, {"grant": ["admin.users"]}) == 403
    assert site.do("roles", "PUT", viewer, {"grant": ["admin.roles"]}) == 200
    revoke = {"revoke": ["admin.settings"]}
    assert site.do("roles", "PUT", "roles/builtin-admin/overrides", revoke) == 403
    site.db.set_role_overrides("builtin-viewer", {"admin.users"}, set())
    assert site.do("roles", "PUT", viewer, {}) == 403
    assert site.rights("vic") == {"read", "admin.users"}


def test_no_role_with_more_rights_is_given_taken_or_deleted(site: _Site) -> None:
    site.role("other", {"admin.settings"})
    site.db.assign_role("vic", "other")
    assert site.do("people", "POST", "users/roles/roles", {"role_id": "other"}) == 403
    assert site.do("people", "DELETE", "users/vic/roles/other") == 403
    assert site.do("roles", "DELETE", "roles/other") == 403
    assert site.do("people", "DELETE", "users/vic") == 403
    assert site.rights("vic") == {"read", "admin.settings"}
    assert site.do("people", "DELETE", "users/vic/roles/builtin-viewer") == 200


@pytest.mark.parametrize("who", ["ann", "service"])
def test_the_full_administration_may_give_every_right(site: _Site, who: str) -> None:
    """``model.skills.write`` is in no role until somebody adds it."""
    assert "model.skills.write" not in site.rights("ann")
    new = {"name": "new", "permissions": "model.skills.write"}
    assert site.do(who, "POST", "roles", new) == 200


# ----- extra rights -----
def test_an_extra_right_is_given_and_taken_by_who_has_it(site: _Site) -> None:
    def put(who: str, *extra: str) -> int:
        return site.do(who, "PUT", "users/vic/extra", {"capabilities": list(extra)})

    assert put("people", "full_access") == 403 and "full_access" in site.error
    assert site.do("people", "PUT", "users/people/extra", {"capabilities": ["code_push"]}) == 403
    assert site.db.list_user_capabilities("vic") == []
    assert put("ann", "full_access") == 200
    assert put("people") == 403
    site.db.set_user_capabilities("people", ["code_push"])
    # What they do not have themselves stays, the rest is theirs to change.
    assert put("people", "full_access", "code_push") == 200
    assert put("people", "full_access") == 200
    assert site.db.list_user_capabilities("vic") == ["full_access"]
    assert put("service") == 200


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [("POST", "/tokens", {}), ("POST", "/channels", _CHAT), ("DELETE", "", None)],
)
def test_who_has_an_extra_right_is_not_acted_for(
    site: _Site, method: str, path: str, body: Any
) -> None:
    site.db.set_user_capabilities("vic", ["full_access"])
    assert site.do("people", method, "users/vic" + path, body) == 403
    site.db.set_user_capabilities("people", ["full_access"])
    assert site.do("people", method, "users/vic" + path, body) == 200


# ----- schedules, which run as their maker -----
_CHANGES: list[dict[str, Any]] = [
    {"initial_message": "else"},
    {"auto_approve": True},
    {"auto_approve_tools": ["bash"]},
    {"cron_expr": "* * * * *"},
    {"enabled": True},
    {"enabled": False, "initial_message": "else"},
    {"name": "else"},
]


def _plan(site: _Site, maker: str) -> dict[str, Any]:
    site.db.create_scheduled_task(
        task_id="plan",
        name="Plan",
        description="",
        schedule_type="cron",
        cron_expr="0 9 * * *",
        at_time="",
        target_mode="auto",
        model="",
        initial_message="say hi",
        auto_approve=False,
        auto_approve_tools=[],
        created_by=maker,
        next_run="2099-01-01T09:00:00",
    )
    return site.db.get_scheduled_task("plan")  # type: ignore[no-any-return]


@pytest.fixture
def planner(site: _Site) -> _Site:
    site.role("plans", {"read", "admin.schedules"})
    site.person("plans", "plans")
    return site


@pytest.mark.parametrize("change", _CHANGES, ids=str)
def test_the_schedule_of_somebody_with_more_rights_stays(
    planner: _Site, change: dict[str, Any]
) -> None:
    before = _plan(planner, "ann")
    planner.db.set_user_capabilities("ann", ["full_access"])
    assert planner.do("plans", "PUT", "schedules/plan", change) == 403
    assert planner.db.get_scheduled_task("plan") == before
    assert planner.do("service", "PUT", "schedules/plan", change) == 200


def test_the_schedule_of_somebody_with_an_extra_right_stays(planner: _Site) -> None:
    before = _plan(planner, "vic")
    planner.db.set_user_capabilities("vic", ["code_push"])
    assert planner.do("plans", "PUT", "schedules/plan", {"name": "else"}) == 403
    assert planner.db.get_scheduled_task("plan") == before


def test_anybody_with_the_right_for_schedules_stops_one(planner: _Site) -> None:
    _plan(planner, "ann")
    assert planner.do("plans", "PUT", "schedules/plan", {"enabled": False}) == 200
    after = planner.db.get_scheduled_task("plan")
    assert not after["enabled"] and after["created_by"] == "ann"
    assert planner.do("plans", "DELETE", "schedules/plan") == 200


@pytest.mark.parametrize("maker", ["plans", "vic"])
def test_a_schedule_within_ones_rights_changes_and_keeps_its_maker(
    planner: _Site, maker: str
) -> None:
    _plan(planner, maker)
    if maker == "plans":  # one's own, also with rights the session does not know yet
        planner.db.assign_role("plans", "people")
        planner.client.app.state.auth_storage = _Older(planner.db, {"read", "admin.schedules"})
    assert planner.do("plans", "PUT", "schedules/plan", {"name": "else"}) == 200
    after = planner.db.get_scheduled_task("plan")
    assert after["name"] == "else" and after["created_by"] == maker


@pytest.mark.parametrize("maker", ["", "gone"])
def test_who_changes_a_schedule_without_a_maker_becomes_it(planner: _Site, maker: str) -> None:
    _plan(planner, maker)
    assert planner.do("plans", "PUT", "schedules/plan", {"enabled": False}) == 200
    assert planner.db.get_scheduled_task("plan")["created_by"] == maker
    assert planner.do("plans", "PUT", "schedules/plan", {"enabled": True}) == 200
    assert planner.db.get_scheduled_task("plan")["created_by"] == "plans"


# ----- the last one -----
def _boss(site: _Site) -> None:
    """The administration comes from a custom role that only `boss` has."""
    site.role("boss", _ADMIN)
    site.person("boss", "boss")
    site.db.unassign_role("ann", "builtin-admin")


_WAYS = {
    "delete the person": ("DELETE", "users/boss", None),
    "take the role": ("DELETE", "users/boss/roles/boss", None),
    "empty the role": ("PUT", "roles/boss", {"permissions": "read"}),
    "one right less": (
        "PUT",
        "roles/boss",
        {"permissions": ",".join(sorted(_ADMIN - {"admin.settings"}))},
    ),
    "delete the role": ("DELETE", "roles/boss", None),
}


@pytest.mark.parametrize("way", _WAYS)
def test_somebody_keeps_the_full_administration(site: _Site, way: str) -> None:
    _boss(site)
    # Not a person: a person who may do this would be a second administrator.
    assert site.do("service", *_WAYS[way]) == 409
    assert site.rights("boss") == _ADMIN
    site.db.assign_role("ann", "builtin-admin")
    assert site.do("service", *_WAYS[way]) == 200


@pytest.mark.parametrize("right", sorted(_FULL_ADMIN))
def test_the_built_in_role_keeps_it_too(site: _Site, right: str) -> None:
    path = "roles/builtin-admin/overrides"
    assert site.do("ann", "PUT", path, {"revoke": [right]}) == 409
    assert site.rights("ann") == _ADMIN


def test_other_rights_may_go(site: _Site) -> None:
    path = "roles/builtin-admin/overrides"
    assert site.do("ann", "PUT", path, {"revoke": ["coordinator.trust.send"]}) == 200
    assert site.do("ann", "PUT", path, {}) == 200


@pytest.mark.parametrize("rights", [{"admin.users", "admin.roles"}, {"admin.roles"}])
def test_where_nobody_has_all_of_it_the_next_best_stays(site: _Site, rights: set[str]) -> None:
    site.db.unassign_role("ann", "builtin-admin")
    if len(rights) == 1:  # else one person for people and one for roles do not count
        site.db.unassign_role("roles", "roles")
    site.role("chief", rights)
    site.person("chief", "chief")
    assert site.do("service", "DELETE", "users/chief") == 409
    site.person("second", "chief")
    assert site.do("service", "DELETE", "users/chief") == 200


def test_the_way_back_for_an_admin_role_that_was_reduced_earlier(site: _Site) -> None:
    site.db.set_role_overrides("builtin-admin", set(), {"admin.orgs"})
    path = "roles/builtin-admin/overrides"
    assert site.do("ann", "PUT", path, {}) == 403
    _restore_admin_role(site.db)  # `pebble-admin create-admin`
    assert site.rights("ann") == _ADMIN
    assert site.do("ann", "PUT", path, {"grant": ["model.skills.write"]}) == 200


def test_who_is_not_there_is_not_found(site: _Site) -> None:
    assert site.do("ann", "DELETE", "users/nobody") == 404
    assert site.do("ann", "DELETE", "users/vic/roles/nothing") == 404


def test_an_end_that_is_no_number_of_days_is_refused(site: Any) -> None:
    make = ("people", "POST", "users/people/tokens")
    for wrong in ("x", "", -1, 0, True, [], {}, 10**9, 10**400):
        assert site.do(*make, {"expires_days": wrong}) == 400, wrong
        assert "expires_days" in site.error
    assert site.db.list_api_tokens("people") == []
    assert site.do(*make, {"expires_days": 30}) == 200
    assert site.do(*make, {"expires_days": None}) == 200
    ends = {bool(t.get("expires")) for t in site.db.list_api_tokens("people")}
    assert ends == {True, False}
