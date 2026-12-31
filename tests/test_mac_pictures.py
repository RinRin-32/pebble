"""Pictures of the owner's Mac go to the owner in person, on every way out."""

from __future__ import annotations

import io
import json
import zipfile
from typing import TYPE_CHECKING, Any

import pytest

from pebble.core.computer import NO_PICTURE, hide_pictures
from pebble.core.export import export_workstream
from pebble.core.storage import get_storage
from pebble.core.trajectory import AttachmentRef
from tests._session_helpers import make_session
from tests.test_coordinator_client import _make_read_client, populated_storage  # noqa: F401
from tests.test_server_attachments_endpoints import (
    _TEST_JWT_SECRET,
    PNG_1x1,
    app_client,  # noqa: F401
)

if TYPE_CHECKING:
    from collections.abc import Iterator

MAC, OTHER = "a" * 64, "b" * 64


def chat(ws_id: str = "ws-A", owner: str = "userA", db: Any = None) -> None:
    """A chat with a picture of the Mac and one from another tool."""
    db = db or get_storage()
    if db.get_workstream(ws_id) is None:
        db.register_workstream(ws_id, user_id=owner, kind="interactive")
    db.save_message(ws_id, "user", "look")
    for aid, tool in ((MAC, "computer"), (OTHER, "read_image")):
        db.save_attachment(aid, "p.png", "image/png", len(PNG_1x1), "image", PNG_1x1)
        call = {"id": tool, "type": "function", "function": {"name": tool, "arguments": "{}"}}
        db.save_message(ws_id, "assistant", "", tool_calls=json.dumps([call]))
        row = db.save_message(ws_id, "tool", f"text of {tool}", tool, tool_call_id=tool)
        db.set_message_attachments(ws_id, row, [aid])
    db.save_message(ws_id, "assistant", "done")


def results(messages: list[dict[str, Any]]) -> list[Any]:
    return [m["content"] for m in messages if m["role"] == "tool"]


def headers(user: str, *scopes: str, source: str = "test") -> dict[str, str]:
    from pebble.core.auth import JWT_AUD_SERVER, create_jwt

    token = create_jwt(
        user_id=user,
        scopes=frozenset(scopes or ("read", "write", "approve")),
        source=source,
        secret=_TEST_JWT_SECRET,
        audience=JWT_AUD_SERVER,
    )
    return {"Authorization": f"Bearer {token}"}


OTHERS = [
    pytest.param(headers("userB"), id="somebody else"),
    pytest.param(headers("userA", source="coordinator"), id="the owner's coordinator"),
    pytest.param(headers("userA", "read", "write", "approve", "service"), id="a service"),
    pytest.param(headers("userA", "read"), id="the owner, only reading"),
]


@pytest.fixture
def client(app_client: Any) -> Iterator[Any]:  # noqa: F811
    chat()
    app_client[0].app.state.auth_storage = get_storage()
    yield app_client[0]


def exported(client: Any, who: dict[str, str]) -> list[Any]:
    answer = client.get("/v1/api/workstreams/ws-A/export", headers=who)
    assert answer.status_code == 200
    return results(answer.json()["messages"])


def test_the_owner_exports_the_pictures(client: Any) -> None:
    mac, other = exported(client, headers("userA"))
    assert [p["type"] for p in mac] == [p["type"] for p in other] == ["text", "image_url"]


@pytest.mark.parametrize("who", OTHERS)
def test_nobody_else_exports_them(client: Any, who: dict[str, str]) -> None:
    mac, other = exported(client, who)
    assert [p["text"] for p in mac] == ["text of computer", NO_PICTURE]
    assert other[1]["type"] == "image_url"


def test_an_export_by_the_admin_has_none(client: Any) -> None:
    db = get_storage()
    db.register_workstream("ws-child", user_id="userA", kind="interactive", parent_ws_id="ws-A")
    chat("ws-child")
    with zipfile.ZipFile(io.BytesIO(export_workstream(db, "ws-A", children=True).data)) as z:
        assert len(z.namelist()) == 2
        assert all(NO_PICTURE in z.read(name).decode() for name in z.namelist())


@pytest.mark.parametrize("form", ["content", "thumbnail", "preview"])
@pytest.mark.parametrize("who", OTHERS)
def test_nobody_else_gets_the_file(client: Any, who: dict[str, str], form: str) -> None:
    path = "/v1/api/workstreams/ws-A/attachments/{}/{}"
    assert client.get(path.format(MAC, form), headers=who).status_code == 404
    missing = client.get(path.format("c" * 64, form), headers=who)
    assert missing.json() == client.get(path.format(MAC, form), headers=who).json()


def test_the_owner_gets_the_file_and_others_the_other_one(client: Any) -> None:
    path = "/v1/api/workstreams/ws-A/attachments/{}/content"
    assert client.get(path.format(MAC), headers=headers("userA")).content == PNG_1x1
    assert client.get(path.format(OTHER), headers=headers("userB")).content == PNG_1x1


def test_a_picture_the_owner_also_sent_is_no_secret(client: Any) -> None:
    db = get_storage()
    db.set_message_attachments("ws-A", db.save_message("ws-A", "user", "see"), [MAC])
    path = f"/v1/api/workstreams/ws-A/attachments/{MAC}/content"
    assert client.get(path, headers=headers("userB")).status_code == 200


def refs(session: Any) -> list[str]:
    return [
        b.attachment_id for t in session.messages for b in t.content if isinstance(b, AttachmentRef)
    ]


@pytest.mark.parametrize(
    ("user", "fork", "kept"),
    [
        ("userA", True, [MAC, OTHER]),
        ("userB", True, [OTHER]),
        ("", True, [OTHER]),
        ("userB", False, [OTHER]),  # the /resume command
        ("userA", False, [MAC, OTHER]),
        ("", False, [MAC, OTHER]),  # pebble itself opens it again
    ],
)
def test_a_copy_has_no_pictures_of_somebody_elses_mac(
    tmp_db: Any, user: str, fork: bool, kept: list[str]
) -> None:
    chat("source")
    session = make_session(user_id=user)
    assert session.resume("source", fork=fork)
    assert refs(session) == kept


def test_nobody_owns_an_unowned_chat(tmp_db: Any) -> None:
    chat("source", owner="")
    session = make_session(user_id="userB")
    assert session.resume("source", fork=True) and refs(session) == [OTHER]


def test_a_copy_with_files_is_saved(tmp_db: Any) -> None:
    chat("source")
    session = make_session(user_id="userB")
    session.resume("source", fork=True)
    saved = get_storage().load_messages(session._ws_id)
    assert results(saved) == [
        f"text of computer\n{NO_PICTURE}",
        "text of read_image\n[file, not copied]",
    ]


def test_the_agent_cannot_put_one_in_the_preview(tmp_db: Any) -> None:
    chat("source")
    session = make_session(ws_id="source", user_id="userA")
    for aid, refused in ((MAC, True), (OTHER, False)):
        item = session._prepare_open_preview("c", {"target": f"attachment:{aid}"})
        assert ("not found" in session._exec_open_preview(item)[1]) is refused


def test_a_coordinator_reads_none(populated_storage: Any) -> None:  # noqa: F811
    chat("child-a", db=populated_storage)
    read = _make_read_client(populated_storage).inspect("child-a")["messages"]
    mac, other = results(read)
    assert mac[1]["text"] == NO_PICTURE and other[1]["type"] == "image_url"


def test_search_finds_only_text(tmp_db: Any) -> None:
    chat("source")
    rows = get_storage().search_history("computer")
    assert rows and all(MAC not in str(r) and "base64" not in str(r) for r in rows)


def call(name: str, call_id: str = "1") -> dict[str, Any]:
    return {"role": "assistant", "tool_calls": [{"id": call_id, "function": {"name": name}}]}


def test_in_doubt_a_picture_is_of_the_mac() -> None:
    picture = {
        "role": "tool",
        "tool_call_id": "1",
        "content": [{"type": "image", "attachment_id": MAC}],
        "_attachments_meta": [{"attachment_id": MAC}],
    }
    hidden = {
        "role": "tool",
        "tool_call_id": "1",
        "content": [{"type": "text", "text": NO_PICTURE}],
    }
    assert hide_pictures([picture]) == [hidden]
    # An id that is used again belongs to the latest call.
    first, second = hide_pictures([call("computer"), picture, call("read_image"), picture])[1::2]
    assert (first, second) == (hidden, picture)
    assert MAC in str(picture)  # the given ones stay as they are
