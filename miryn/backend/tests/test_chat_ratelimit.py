import asyncio
from collections import Counter
from datetime import datetime, timezone
from threading import Event
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.api import chat
from app.api.chat import get_current_user_id
from app.main import app
from app.schemas.chat import ChatRequest

client = TestClient(app)

MOCK_USER_ID = "00000000-0000-0000-0000-000000000000"
DAY = f"msg_day:{MOCK_USER_ID}:20260601"
HOUR = f"msg_hour:{MOCK_USER_ID}:2026060112"


@pytest.fixture
def mock_user(monkeypatch):
    # The global per-minute middleware has a separate Redis client reference.
    middleware_redis = MagicMock()
    middleware_redis.eval.return_value = 1
    monkeypatch.setattr("app.core.rate_limit.redis_client", middleware_redis)
    app.dependency_overrides[get_current_user_id] = lambda: MOCK_USER_ID
    yield
    app.dependency_overrides.clear()


@pytest.fixture
def quota(monkeypatch, mock_user):
    counts = Counter()

    def evaluate(script, numkeys, day, hour, *limits):
        if script == chat._RELEASE_MESSAGE:
            counts.subtract([day, hour])
            return 0
        for index, (key, limit) in enumerate(zip((day, hour), limits), 1):
            if counts[key] >= limit:
                return index
        counts.update([day, hour])
        return 0

    redis = MagicMock()
    redis.eval.side_effect = evaluate
    monkeypatch.setattr(chat, "redis_client", redis)
    clock = MagicMock()
    clock.now.return_value = datetime(2026, 6, 1, 12, tzinfo=timezone.utc)
    monkeypatch.setattr(chat, "datetime", clock)
    monkeypatch.setattr(chat, "has_sql", lambda: False)
    monkeypatch.setattr(chat, "_create_conversation_with_fallback", lambda *a, **kw: "conv-123")
    monkeypatch.setattr(chat, "_touch_conversation_updated_at", MagicMock())
    return counts


@pytest.mark.parametrize("key, limit, detail", [(HOUR, 20, "Hourly"), (DAY, 50, "Daily")])
def test_chat_rate_limit_boundary(quota, key, limit, detail):
    quota[key] = limit - 1
    with patch.object(chat.orchestrator, "handle_message", return_value={"response": "hi"}) as handle:
        allowed = client.post("/chat/", json={"message": "hello"})
        assert allowed.status_code == 200
        assert allowed.json()["response"] == "hi"
        assert quota[key] == limit
        before = quota.copy()
        rejected = client.post("/chat/", json={"message": "another"})
        assert rejected.status_code == 429
        assert f"{detail} message limit reached" in rejected.json()["detail"]
        assert quota == before
        handle.assert_awaited_once()


@pytest.mark.parametrize("failure", [RuntimeError("unavailable"), asyncio.TimeoutError(), chat.QuotaExhausted()])
def test_provider_failure_and_cached_notice_are_free(quota, failure):
    # Exercise handle_message itself. It turns exceptions into nonempty HTTP 200 replies.
    cache = MagicMock()
    cache.get.return_value = None
    payload = {"message": "hello", "idempotency_key": "retry"}
    with patch.object(chat.orchestrator.memory, "cache", cache), \
         patch.object(chat.orchestrator.identity, "get_identity", return_value={}), \
         patch.object(chat.orchestrator.identity, "detect_conflicts", new=AsyncMock(return_value=[])), \
         patch.object(chat.orchestrator.memory, "retrieve_context", new=AsyncMock(return_value=[])), \
         patch.object(chat.orchestrator.memory, "store_conversation", new=AsyncMock()), \
         patch("app.services.recent_turns.fetch_recent_turns", new=AsyncMock(return_value=[])), \
         patch("app.services.orchestrator.FactStore"), \
         patch.object(chat.orchestrator.llm, "chat", side_effect=failure) as generate:
        first = client.post("/chat/", json=payload)
        assert first.status_code == 200
        assert "try again" in first.json()["response"]
        assert "generation_failed" not in first.json()
        cache.get.return_value = cache.setex.call_args.args[2]
        replay = client.post("/chat/", json=payload)
        assert replay.json() == first.json()
        generate.assert_awaited_once()
    assert quota[DAY] == quota[HOUR] == 0
    assert chat.redis_client.eval.call_count == 4


@pytest.mark.parametrize("use_sql", [False, True])
@pytest.mark.parametrize("result", [{"response": ""}, {"response": "  "}, RuntimeError("setup failed")])
def test_no_reply_releases_both_windows(quota, result, use_sql):
    with patch.object(chat, "has_sql", return_value=use_sql), \
         patch.object(chat, "get_sql_session"), \
         patch.object(chat.orchestrator, "handle_message", side_effect=[result, {"response": "hi"}]):
        assert client.post("/chat/", json={"message": "hello"}).status_code == 200
        assert quota[DAY] == quota[HOUR] == 0
        assert client.post("/chat/", json={"message": "again"}).json()["response"] == "hi"
        assert quota[DAY] == quota[HOUR] == 1


def test_unavailable_redis_fails_open_without_refunding_anyone(quota):
    chat.redis_client.eval.side_effect = ConnectionError("offline")
    with patch.object(chat.orchestrator, "handle_message", return_value={"response": ""}) as handle:
        assert client.post("/chat/", json={"message": "hi"}).status_code == 200
        handle.assert_awaited_once()
    chat.redis_client.eval.assert_called_once()


@pytest.fixture
def stream(quota, monkeypatch):
    monkeypatch.setattr(chat, "_prepare_stream_context", AsyncMock(return_value=({}, [], [])))
    monkeypatch.setattr(chat, "_fire_and_forget", lambda coro, *a: coro.close())
    monkeypatch.setattr(chat, "FactStore", MagicMock())

    def setup(*events):
        async def fake_stream_chat(**kwargs):
            for event in events:
                if isinstance(event, BaseException):
                    raise event
                yield event

        monkeypatch.setattr(chat.orchestrator.llm, "stream_chat", fake_stream_chat)

    return setup


@pytest.mark.parametrize("events", [
    (), ("", "  "), (RuntimeError("failed"),), (asyncio.TimeoutError(),), (chat.QuotaExhausted(),),
])
def test_stream_without_reply_releases_both_windows(quota, stream, events):
    stream(*events)
    response = client.post("/chat/stream", json={"message": "hello"})
    assert response.status_code == 200
    assert quota[DAY] == quota[HOUR] == 0
    assert chat.redis_client.eval.call_count == 2


def test_pending_stream_holds_last_slot_until_failure(quota, stream):
    quota[HOUR] = 19
    stream(RuntimeError("failed before first token"))

    async def exercise():
        request = ChatRequest(message="hello")
        response = await chat.stream_message(request, MOCK_USER_ID)
        with pytest.raises(chat.HTTPException) as blocked:
            await chat.send_message(request, MOCK_USER_ID)
        assert blocked.value.status_code == 429
        assert "error" in await anext(response.body_iterator)
        await response.body_iterator.aclose()
        assert quota[HOUR] == 19
        await chat.send_message(request, MOCK_USER_ID)

    with patch.object(chat.orchestrator, "handle_message", return_value={"response": "hi"}) as handle:
        asyncio.run(exercise())
        handle.assert_awaited_once()
    assert quota[HOUR] == 20
    assert quota[DAY] == 1


def test_stream_success_counts_once_for_all_chunks(quota, stream):
    stream("Hello", " there.")
    response = client.post("/chat/stream", json={"message": "hello"})
    assert '"chunk": "Hello"' in response.text
    assert '"chunk": " there."' in response.text
    assert quota[DAY] == quota[HOUR] == 1


def test_stream_error_after_first_token_still_counts(quota, stream):
    stream("Hello", RuntimeError("connection lost"))
    response = client.post("/chat/stream", json={"message": "hello"})
    assert '"chunk": "Hello"' in response.text
    assert '"error"' in response.text
    assert quota[DAY] == quota[HOUR] == 1


def test_disconnect_at_first_yield_still_counts(quota, stream):
    stream("Hello", " there.")

    async def disconnect():
        response = await chat.stream_message(ChatRequest(message="hi"), MOCK_USER_ID)
        assert "Hello" in await anext(response.body_iterator)
        await response.body_iterator.aclose()

    asyncio.run(disconnect())
    assert quota[DAY] == quota[HOUR] == 1


def test_cancellation_sending_headers_releases_unstarted_stream(quota, stream):
    stream("Hello.")

    async def disconnect():
        response = await chat.stream_message(ChatRequest(message="hi"), MOCK_USER_ID)
        started = asyncio.Event()

        async def send(event):
            assert event["type"] == "http.response.start"
            started.set()
            await asyncio.Event().wait()

        task = asyncio.create_task(response({}, asyncio.Event().wait, send))
        await asyncio.wait_for(started.wait(), timeout=2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(disconnect())
    assert quota[DAY] == quota[HOUR] == 0
    assert chat.redis_client.eval.call_count == 2


def test_stream_preparation_failure_releases_reservation(quota, stream):
    chat._prepare_stream_context.side_effect = RuntimeError("setup failed")
    with pytest.raises(RuntimeError, match="setup failed"):
        asyncio.run(chat.stream_message(ChatRequest(message="hi"), MOCK_USER_ID))
    assert quota[DAY] == quota[HOUR] == 0
    assert chat.redis_client.eval.call_count == 2


def test_cancellation_during_reservation_refunds_only_an_admitted_request(quota):
    evaluate = chat.redis_client.eval.side_effect

    async def cancel_request():
        started = asyncio.Event()
        resume = Event()
        loop = asyncio.get_running_loop()

        def delayed_eval(script, *args):
            if script == chat._RESERVE_MESSAGE:
                loop.call_soon_threadsafe(started.set)
                resume.wait(timeout=2)
            return evaluate(script, *args)

        chat.redis_client.eval.side_effect = delayed_eval
        pending = asyncio.create_task(chat.stream_message(ChatRequest(message="hi"), MOCK_USER_ID))
        await asyncio.wait_for(started.wait(), timeout=2)
        pending.cancel()
        resume.set()
        with pytest.raises(asyncio.CancelledError):
            await pending

    asyncio.run(cancel_request())
    assert quota[DAY] == quota[HOUR] == 0
    quota[HOUR] = 20
    asyncio.run(cancel_request())
    assert quota[HOUR] == 20
    assert quota[DAY] == 0


def test_disconnect_before_first_token_releases_original_windows(quota, stream):
    stream(" ", asyncio.CancelledError())

    async def disconnect():
        response = await chat.stream_message(ChatRequest(message="hi"), MOCK_USER_ID)
        chat.datetime.now.return_value = datetime(2026, 6, 2, tzinfo=timezone.utc)
        with pytest.raises(asyncio.CancelledError):
            async for _ in response.body_iterator:
                pass

    asyncio.run(disconnect())
    assert quota[DAY] == quota[HOUR] == 0
    assert chat.redis_client.eval.call_count == 2


@patch("app.api.chat.redis_client")
@patch("app.api.chat.get_db")
@patch("app.api.chat.get_sql_session")
@patch("app.api.chat.has_sql")
def test_chat_stream_falls_back_when_sql_session_unavailable(
    mock_has_sql,
    mock_get_sql_session,
    mock_get_db,
    mock_redis,
    mock_user,
):
    mock_redis.eval.return_value = 0
    mock_has_sql.side_effect = [True, False, False]
    mock_get_sql_session.side_effect = RuntimeError("sql unavailable")

    mock_db = MagicMock()
    mock_get_db.return_value = mock_db
    mock_db.table().insert().execute.return_value = MagicMock(data=[{"id": "conv-stream"}])
    mock_db.table().update().eq().execute.return_value = MagicMock()

    async def fake_stream_chat(*args, **kwargs):
        yield "hello"

    with patch("app.api.chat.orchestrator.identity.get_identity", return_value={}), \
         patch("app.api.chat.orchestrator.memory.retrieve_context", new=AsyncMock(return_value=[])), \
         patch("app.api.chat.orchestrator.memory.store_conversation", new=AsyncMock(return_value=None)), \
         patch("app.api.chat.orchestrator.llm.stream_chat", fake_stream_chat), \
         patch("app.api.chat.orchestrator.llm.complete_sentence", new=AsyncMock(return_value=".")), \
         patch("app.api.chat.fetch_recent_turns", new=AsyncMock(return_value=[])), \
         patch("app.api.chat.FactStore"), \
         patch("app.api.chat._fire_and_forget", side_effect=lambda coro, *a: coro.close()):
        response = client.post("/chat/stream", json={"message": "hello"})

    assert response.status_code == 200
    assert '"chunk": "hello"' in response.text
    assert '"conversation_id": "conv-stream"' in response.text


def test_chat_stream_saves_sentence_complete_reply():
    incomplete = "Instead of bringing relief"
    scheduled = []

    async def fake_stream_chat(*args, **kwargs):
        yield incomplete

    async def drain():
        await asyncio.gather(*(coro for coro, _, _ in scheduled))

    async def exercise():
        response = await chat.stream_message(ChatRequest(message="How am I really doing?"), MOCK_USER_ID)
        events = [event async for event in response.body_iterator]
        await drain()
        return events

    with patch("app.api.chat._enforce_message_rate_limit", new=AsyncMock()), \
         patch("app.api.chat.has_sql", return_value=False), \
         patch("app.api.chat._create_conversation_with_fallback", return_value="conv-complete"), \
         patch("app.api.chat._touch_conversation_updated_at"), \
         patch("app.api.chat._prepare_stream_context", new=AsyncMock(return_value=({}, [], []))), \
         patch("app.api.chat.score_message_heuristic", return_value=[]), \
         patch("app.api.chat.FactStore") as fact_store, \
         patch("app.api.chat._store_stream_facts", new=AsyncMock()), \
         patch("app.api.chat.orchestrator.llm.stream_chat", fake_stream_chat), \
         patch("app.api.chat.orchestrator.llm.complete_sentence", new=AsyncMock(return_value=", it left you looking for something steadier.")), \
         patch("app.api.chat.analyze_reflection.delay", return_value=None), \
         patch("app.api.chat._fire_and_forget", side_effect=lambda coro, label, user_id: scheduled.append((coro, label, user_id))), \
         patch("app.api.chat._background_stream_postprocess", new=AsyncMock()) as postprocess:
        fact_store.return_value.list_top.return_value = []
        events = asyncio.run(exercise())

    assert any("steadier." in event for event in events)
    saved_reply = postprocess.call_args.kwargs["response"]
    assert saved_reply.endswith((".", "!", "?"))
