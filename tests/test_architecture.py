"""Contracts of extracted components, independent from the Telegram application."""
import ast
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from sdp.engines import CobaltEngine, EngineRegistry, EngineRequest, TikwmEngine, YtdlpEngine
from sdp.access import AccessPolicy


@pytest.mark.asyncio
async def test_ytdlp_adapter_preserves_quality_and_silent_policy():
    video = AsyncMock(return_value="sent_silent")
    audio = AsyncMock(return_value=("sent", "message"))
    engine = YtdlpEngine(video, audio)
    request = EngineRequest(None, None, "url", False, (720, 480), True)
    result = await engine.run(request)
    assert result.terminal and result.delivered
    video.assert_awaited_once_with(None, None, "url", "url", [720, 480], True, allow_silent=True)
    result = await engine.run(EngineRequest(None, None, "url", audio=True))
    assert result.sent_message == "message"


@pytest.mark.asyncio
async def test_disabled_engine_never_contacts_service():
    send = AsyncMock()
    result = await CobaltEngine(send, lambda: False).run(EngineRequest(None, None, "url"))
    assert result.status == "unavailable"
    send.assert_not_awaited()


@pytest.mark.asyncio
async def test_carousel_raw_path_does_not_introduce_cache():
    video = AsyncMock()
    raw = AsyncMock(return_value=("sent", "message"))
    result = await YtdlpEngine(video, AsyncMock(), raw).run(
        EngineRequest(None, None, "url", strict=False, ladder=(720,), use_cache=False))
    video.assert_not_awaited()
    raw.assert_awaited_once_with(None, None, "url", [720], False, allow_silent=True)
    assert result.delivered


@pytest.mark.asyncio
async def test_delivery_errors_propagate_without_fallback_inside_adapter():
    send = AsyncMock(side_effect=TimeoutError())
    with pytest.raises(TimeoutError):
        await TikwmEngine(send).run(EngineRequest(None, None, "url"))
    send.assert_awaited_once()


@pytest.mark.asyncio
async def test_registry_unknown_engine_is_explicitly_unavailable():
    result = await EngineRegistry([]).run("missing", EngineRequest(None, None, "url"))
    assert result.status == "unavailable" and not result.delivered


def test_components_do_not_import_entrypoint():
    for path in (Path(__file__).resolve().parent.parent / "sdp").glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert all(alias.name not in {"bot", "sdp_bot"} for alias in node.names)
            if isinstance(node, ast.ImportFrom):
                assert node.module not in {"bot", "sdp_bot"}
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                assert node.func.id not in {"exec", "eval", "globals"}


def test_handler_registration_order_and_instance_isolation():
    from helper import load_bot
    first, second = load_bot(), load_bot()
    expected = ["cmd_version", "cmd_id", "cmd_backup", "cmd_cookies", "on_cookies_text",
                "on_cookies_document", "cmd_start", "handle_message"]
    assert [handler.callback.__name__ for handler in first.dp.message.handlers] == expected
    assert all(handler.callback.__self__ is first._telegram_handlers
               for handler in first.dp.message.handlers)
    assert all(handler.callback.__self__ is second._telegram_handlers
               for handler in second.dp.message.handlers)
    assert first._telegram_handlers is not second._telegram_handlers


def test_maintenance_state_stays_live_and_isolated_after_wiring():
    from helper import load_bot
    first, second = load_bot(), load_bot()
    first._telegram_handlers.deps.set__restoring(True)
    assert first._http_routes.deps.get__restoring() is True
    assert first._restoring is True
    assert second._http_routes.deps.get__restoring() is False
    first._telegram_handlers.deps.set__restoring(False)
    assert first._http_routes.deps.get__restoring() is False


@pytest.mark.asyncio
async def test_registered_command_executes_component_without_network():
    from helper import load_bot
    from types import SimpleNamespace
    bot = load_bot()
    message = SimpleNamespace(from_user=SimpleNamespace(id=42), reply=AsyncMock())
    callback = next(handler.callback for handler in bot.dp.message.handlers
                    if handler.callback.__name__ == "cmd_id")
    await callback(message)
    message.reply.assert_awaited_once()
    assert "42" in message.reply.call_args.args[0]


def test_entrypoint_only_delegates_extracted_blocks():
    from helper import ROOT
    tree = ast.parse((ROOT / "bot.py").read_text(encoding="utf-8"))
    expected = {"start_web_server", "cmd_start", "handle_message", "cmd_cookies", "on_cookies_document",
                "ytdlp_download", "try_ytdlp_send", "handle_cobalt", "handle_tikwm", "send_media"}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in expected:
            assert len(node.body) == 1 and isinstance(node.body[0], ast.Return)
            expected.remove(node.name)
    assert not expected


@pytest.mark.parametrize("healthy,whitelist,user,chat,group,expected", [
    (False, False, 1, -10, True, "none"),
    (False, True, 777, 777, False, "admin"),
    (True, False, 1, 1, False, "extended"),
    (True, True, 1, 1, False, "none"),
    (True, True, 1, -10, True, "extended"),
    (True, True, 1, -11, True, "none"),
])
def test_access_policy_fail_closed_and_whitelist(healthy, whitelist, user, chat, group, expected):
    policy = AccessPolicy(False, 777, healthy, whitelist, frozenset(), frozenset({"-10"}))
    assert policy.resolve(user, chat, group) == expected


def test_lite_admin_cannot_bypass_private_chat_restriction():
    policy = AccessPolicy(True, 777, True, False, frozenset({"-10"}), frozenset())
    assert policy.resolve(777, 777, False) == "none"
    assert policy.resolve(777, -10, True) == "lite"
    assert policy.resolve(777, -11, True) == "none"


def test_web_signature_expiry_and_tampering():
    import hashlib
    import hmac
    import time
    from urllib.parse import urlencode
    from sdp.web_auth import verify_webapp_init_data
    token = "1:test"
    def signed(timestamp):
        values = {"auth_date": str(timestamp), "user": '{"id":42}'}
        check = "\n".join(f"{key}={values[key]}" for key in sorted(values))
        secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
        values["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
        return urlencode(values)
    fresh = signed(int(time.time()))
    assert verify_webapp_init_data(fresh, token, 60) == {"id": 42}
    assert verify_webapp_init_data(fresh, "wrong-token", 60) is None
    assert verify_webapp_init_data(signed(int(time.time()) - 120), token, 60) is None


def test_database_instances_do_not_share_connections_or_generations(tmp_path):
    from sdp.database import Database
    from sdp.migrations import migrate
    first = Database(lambda: str(tmp_path / "first.db"), lambda: 100)
    second = Database(lambda: str(tmp_path / "second.db"), lambda: 100)
    try:
        migrate(first.connection())
        migrate(second.connection())
        first.connection().execute("INSERT INTO events(ts,url) VALUES(1,'first')")
        first.connection().commit()
        assert first.stats()["total"] == 1
        assert second.stats()["total"] == 0
        first.reopen()
        assert first.generation == 1 and second.generation == 0
        assert first.stats()["total"] == 1
    finally:
        first.connection().close()
        second.connection().close()


@pytest.mark.asyncio
async def test_repository_history_and_recovery_without_bot_import(tmp_path):
    from sdp.database import Database
    from sdp.migrations import migrate
    store = Database(lambda: str(tmp_path / "jobs.db"), lambda: 1)
    migrate(store.connection())
    try:
        await store.save_jobs([
            {"id": "a", "user_id": 1, "chat_id": 1, "ts": 1, "updated": 1, "status": "queued"},
            {"id": "b", "user_id": 2, "chat_id": 2, "ts": 2, "updated": 2, "status": "sending"},
        ])
        assert [job["id"] for job in await store.history(1)] == ["a"]
        await store.recover_jobs()
        assert (await store.history(2))[0]["delivery_uncertain"] is True
        assert (await store.history(1))[0]["interrupted_stage"] == "queued"
    finally:
        store.connection().close()
