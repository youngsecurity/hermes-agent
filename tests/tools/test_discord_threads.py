"""Behavioral tests for Discord thread discovery through the public tool."""

import json
from unittest.mock import patch

import pytest

from tools.discord_tool import DiscordAPIError, discord_core, get_dynamic_schema_core


@pytest.fixture(autouse=True)
def discord_environment(monkeypatch):
    monkeypatch.setenv("DISCORD_BOT_TOKEN", "test-token")
    monkeypatch.setattr("hermes_cli.config.load_config", dict)


def test_lists_active_threads_for_only_the_requested_parent():
    payload = {
        "threads": [
            {"id": "800", "name": "Open discussion", "type": 11,
             "parent_id": "11", "owner_id": "42", "message_count": 7,
             "thread_metadata": {"archived": False, "locked": False}},
            {"id": "801", "name": "Other channel", "type": 12,
             "parent_id": "12", "thread_metadata": {"archived": False, "locked": True}},
        ],
        "members": [],
    }
    with patch("tools.discord_tool._discord_request", return_value=payload) as request:
        result = json.loads(discord_core("list_threads", guild_id="111", channel_id="11"))
    assert "error" not in result, result
    assert result["count"] == 1
    assert result["has_more"] is False
    assert result["threads"][0] == {
        "id": "800", "name": "Open discussion", "guild_id": "111",
        "parent_id": "11", "type": "public_thread", "owner_id": "42",
        "message_count": 7, "member_count": None, "last_message_id": None,
        "archived": False, "locked": False, "archive_timestamp": None,
        "auto_archive_duration": None,
        "url": "https://discord.com/channels/111/800",
    }
    request.assert_called_once_with("GET", "/guilds/111/threads/active", "test-token")


@pytest.mark.parametrize("scope,path,cursor", [
    ("public", "/channels/11/threads/archived/public", "2026-12-20T12:00:00+00:00"),
    ("private", "/channels/11/threads/archived/private", "2026-12-20T12:00:00+00:00"),
    ("joined_private", "/channels/11/users/@me/threads/archived/private", "800"),
])
def test_archived_thread_pages_supply_a_reusable_before_cursor(scope, path, cursor):
    payload = {"threads": [{
        "id": "800", "guild_id": "111", "parent_id": "11", "type": 11,
        "name": "Archived discussion", "thread_metadata": {
            "archived": True, "locked": True,
            "archive_timestamp": "2026-12-20T12:00:00+00:00",
        },
    }], "members": [], "has_more": True}
    with patch("tools.discord_tool._discord_request", side_effect=[payload, {
        "threads": [], "members": [], "has_more": False,
    }]) as request:
        first = json.loads(discord_core(
            "list_archived_threads", channel_id="11", archived_scope=scope, limit=1,
        ))
        assert "error" not in first, first
        assert first["count"] == 1
        assert first["has_more"] is True
        assert first["next_before"] == cursor
        assert first["threads"][0]["archived"] is True
        assert first["threads"][0]["locked"] is True
        second = json.loads(discord_core(
            "list_archived_threads", channel_id="11", archived_scope=scope,
            limit=1, before=first["next_before"],
        ))
    assert second["count"] == 0
    assert second["has_more"] is False
    assert second["next_before"] is None
    assert request.call_args_list[0].args == ("GET", path, "test-token")
    assert request.call_args_list[0].kwargs == {"params": {"limit": "1"}}
    assert request.call_args_list[1].kwargs == {"params": {"limit": "1", "before": cursor}}


@pytest.mark.parametrize("action,kwargs,field", [
    ("list_threads", {"guild_id": "111?limit=1"}, "guild_id"),
    ("list_threads", {"guild_id": "111", "channel_id": " 11"}, "channel_id"),
    ("list_threads", {"guild_id": "111", "channel_id": 0}, "channel_id"),
    ("list_threads", {"guild_id": "111", "channel_id": False}, "channel_id"),
    ("list_threads", {"guild_id": "111", "channel_id": None}, "channel_id"),
    ("list_archived_threads", {"channel_id": "11/threads"}, "channel_id"),
    ("list_archived_threads", {"channel_id": "11", "before": "800"}, "before"),
    ("list_archived_threads", {"channel_id": "11", "before": "2026-12-20"}, "before"),
    ("list_archived_threads", {"channel_id": "11", "archived_scope": "joined_private",
                               "before": "2026-12-20T12:00:00Z"}, "before"),
])
def test_invalid_identifiers_and_cursors_are_rejected_without_requests(action, kwargs, field):
    with patch("tools.discord_tool._discord_request") as request:
        result = json.loads(discord_core(action, **kwargs))
    assert field in result["error"]
    request.assert_not_called()


@pytest.mark.parametrize("action,kwargs,hint", [
    ("list_threads", {"guild_id": "111"}, "VIEW_CHANNEL"),
    ("list_archived_threads", {"channel_id": "11"}, "READ_MESSAGE_HISTORY"),
    ("list_archived_threads", {"channel_id": "11", "archived_scope": "private"}, "MANAGE_THREADS"),
])
def test_permission_failures_are_errors_not_empty_thread_lists(action, kwargs, hint):
    with patch("tools.discord_tool._discord_request", side_effect=DiscordAPIError(403, "Missing Access")):
        result = json.loads(discord_core(action, **kwargs))
    assert "403" in result["error"]
    assert hint in result["error"]
    assert "threads" not in result


@pytest.mark.parametrize("action,kwargs,field", [
    ("list_threads", {}, "guild_id"),
    ("list_archived_threads", {}, "channel_id"),
    ("list_archived_threads", {"channel_id": "11", "archived_scope": "typo"}, "archived_scope"),
])
def test_missing_parameters_and_unknown_scope_do_not_hit_discord(action, kwargs, field):
    with patch("tools.discord_tool._discord_request") as request:
        result = json.loads(discord_core(action, **kwargs))
    assert field in result["error"]
    request.assert_not_called()


@pytest.mark.parametrize("limit,expected", [(0, "1"), (300, "100"), (None, "50")])
def test_archived_page_size_is_bounded(limit, expected):
    with patch("tools.discord_tool._discord_request", return_value={
        "threads": [], "has_more": False,
    }) as request:
        result = json.loads(discord_core("list_archived_threads", channel_id="11", limit=limit))
    assert result["count"] == 0
    assert request.call_args.kwargs["params"] == {"limit": expected}


def test_active_guild_listing_is_complete_and_preserves_locked_state():
    payload = {"threads": [{
        "id": str(i), "parent_id": "11", "type": 12,
        "thread_metadata": {"archived": False, "locked": True},
    } for i in range(1000, 1105)]}
    with patch("tools.discord_tool._discord_request", return_value=payload):
        result = json.loads(discord_core("list_threads", guild_id="111", limit=1))
    assert result["count"] == 105
    assert len(result["threads"]) == result["count"]
    assert all(thread["locked"] is True for thread in result["threads"])
    assert result["has_more"] is False


def test_thread_actions_follow_dynamic_schema_and_runtime_allowlist(monkeypatch):
    caps = {"detected": True, "has_members_intent": False, "has_message_content": False}
    with patch("tools.discord_tool._detect_capabilities_nonblocking", return_value=caps):
        schema = get_dynamic_schema_core()
        props = schema["parameters"]["properties"]
        assert {"list_threads", "list_archived_threads"} <= set(props["action"]["enum"])
        assert "joined_private" in props["archived_scope"]["enum"]
        monkeypatch.setattr("hermes_cli.config.load_config", lambda: {
            "discord": {"server_actions": ["fetch_messages"]},
        })
        schema = get_dynamic_schema_core()
    assert "list_threads" not in schema["parameters"]["properties"]["action"]["enum"]
    with patch("tools.discord_tool._discord_request") as request:
        result = json.loads(discord_core("list_threads", guild_id="111"))
    assert "disabled by config" in result["error"]
    request.assert_not_called()


def test_registered_handler_forwards_archived_scope_and_cursor():
    from tools.registry import registry

    with patch("tools.discord_tool._discord_request", return_value={
        "threads": [], "has_more": False,
    }) as request:
        result = json.loads(registry._tools["discord"].handler({
            "action": "list_archived_threads", "channel_id": "11",
            "archived_scope": "joined_private", "before": "800", "limit": 2,
        }))
    assert "error" not in result
    request.assert_called_once_with(
        "GET", "/channels/11/users/@me/threads/archived/private", "test-token",
        params={"limit": "2", "before": "800"},
    )
