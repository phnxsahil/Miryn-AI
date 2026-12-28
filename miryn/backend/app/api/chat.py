import asyncio
import json
import logging
from contextlib import nullcontext
from datetime import datetime, timezone, timedelta
from uuid import UUID, uuid4
import redis.asyncio as aioredis

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse
from sqlalchemy import text

from app.core.cache import publish_event
from app.core.database import get_db, get_sql_session, has_sql
from app.core.cache import redis_client
from app.core.encryption import decrypt_text
from app.core.security import get_current_user_id
from app.core.timefmt import iso_with_utc
from app.config import settings
from app.schemas.chat import ChatRequest, ChatResponse, PinUpdate, TitleUpdate
from app.services.importance import make_conversation_title, score_message_heuristic
from app.services.fact_store import FactStore
from app.services.memory_layer import chat_tier_for
from app.services.llm_service import QuotaExhausted, _has_sentence_ending
from app.services.recent_turns import fetch_recent_turns
from app.services.orchestrator import ConversationOrchestrator
from app.workers.reflection_worker import analyze_reflection

router = APIRouter(prefix="/chat", tags=["chat"])

orchestrator = ConversationOrchestrator()
logger = logging.getLogger(__name__)
BUSY_REPLY = "I'm a bit busy right now - give me a minute and try again."


# Check both windows and reserve atomically. Return the full window's key index
# (1 for day, 2 for hour), or 0 after reserving both.
_RESERVE_MESSAGE = """
if tonumber(redis.call('GET', KEYS[1]) or '0') >= tonumber(ARGV[1]) then return 1 end
if tonumber(redis.call('GET', KEYS[2]) or '0') >= tonumber(ARGV[2]) then return 2 end
if redis.call('INCR', KEYS[1]) == 1 then redis.call('EXPIRE', KEYS[1], 86400) end
if redis.call('INCR', KEYS[2]) == 1 then redis.call('EXPIRE', KEYS[2], 3600) end
return 0
"""

# DECR alone would recreate an expired key with a negative count and no TTL.
_RELEASE_MESSAGE = """
for _, key in ipairs(KEYS) do
    if tonumber(redis.call('GET', key) or '0') > 0 then redis.call('DECR', key) end
end
return 0
"""


class _MessageReservation:
    """Only an outstanding reservation has keys. Commit and release are final."""

    def __init__(self, keys: tuple[str, str] | None):
        self.keys = keys

    def commit(self) -> None:
        # The increment already happened. No further writes are needed.
        self.keys = None

    async def release(self) -> None:
        if self.keys is None:
            return
        keys, self.keys = self.keys, None
        try:
            await asyncio.shield(asyncio.to_thread(redis_client.eval, _RELEASE_MESSAGE, 2, *keys))
        except Exception:
            logger.warning("Could not release chat quota", exc_info=True)


async def _enforce_message_rate_limit(user_id: str) -> tuple[str, str] | None:
    now = datetime.now(timezone.utc)
    keys = (f"msg_day:{user_id}:{now:%Y%m%d}", f"msg_hour:{user_id}:{now:%Y%m%d%H}")

    def reserve():
        try:
            return redis_client.eval(
                _RESERVE_MESSAGE, 2, *keys, settings.MAX_MESSAGES_PER_DAY, settings.MAX_MESSAGES_PER_HOUR
            )
        except Exception:
            # Fail open if Redis is down. Never refund an unconfirmed reservation.
            logger.warning("Rate limit check failed", exc_info=True)
            return None

    pending = asyncio.create_task(asyncio.to_thread(reserve))
    try:
        limit = await asyncio.shield(pending)
    except asyncio.CancelledError:
        # Cancelling the waiter cannot stop a Redis write in the worker thread.
        async def undo_if_reserved():
            if (await pending) == 0:
                await _MessageReservation(keys).release()

        await asyncio.shield(undo_if_reserved())
        raise

    if limit == 1:
        raise HTTPException(429, "Daily message limit reached. Resets at midnight.")
    if limit == 2:
        raise HTTPException(429, "Hourly message limit reached. Try again soon.")
    return keys if limit == 0 else None


def _sanitize_error(exc: Exception) -> str:
    """Return a clean user-facing error â never expose raw API responses."""
    err = str(exc).lower()
    if "429" in err or "quota" in err or "resource_exhausted" in err or "rate" in err:
        return "The AI service is at capacity right now. Please try again in a minute."
    if "timeout" in err or "timed out" in err:
        return "The request timed out. Please try again."
    if "connection" in err or "network" in err:
        return "Connection issue. Please check your network and try again."
    return "Something went wrong. Please try again."


def _validate_conversation_owner(conversation_id: str, user_id: str) -> None:
    if not conversation_id:
        return

    if has_sql():
        with get_sql_session() as session:
            row = session.execute(
                text("SELECT user_id, is_deleted FROM conversations WHERE id = :conversation_id LIMIT 1"),
                {"conversation_id": conversation_id},
            ).mappings().first()
        # A deleted conversation is gone for the owner too: posting to it must
        # not resurrect its history into the reply prompt.
        if not row or row.get("is_deleted"):
            raise HTTPException(status_code=404, detail="Conversation not found")
        if str(row["user_id"]) != str(user_id):
            raise HTTPException(status_code=403, detail="Conversation does not belong to this user")
        return

    db = get_db()
    response = (
        db.table("conversations")
        .select("user_id, is_deleted")
        .eq("id", conversation_id)
        .limit(1)
        .execute()
    )
    if not response.data or response.data[0].get("is_deleted"):
        raise HTTPException(status_code=404, detail="Conversation not found")
    if str(response.data[0].get("user_id")) != str(user_id):
        raise HTTPException(status_code=403, detail="Conversation does not belong to this user")


def _create_conversation_with_fallback(user_id: str, title: str, sql_session=None) -> str:
    conversation_id = str(uuid4())

    if sql_session is not None:
        try:
            sql_session.execute(
                text("INSERT INTO conversations (id, user_id, title) VALUES (:id, :user_id, :title)"),
                {"id": conversation_id, "user_id": user_id, "title": title},
            )
            return conversation_id
        except Exception:
            logger.exception("Failed to create conversation via provided SQL session")

    elif has_sql():
        try:
            with get_sql_session() as session:
                session.execute(
                    text("INSERT INTO conversations (id, user_id, title) VALUES (:id, :user_id, :title)"),
                    {"id": conversation_id, "user_id": user_id, "title": title},
                )
                return conversation_id
        except Exception:
            logger.exception("Failed to create conversation via SQL fallback")

    try:
        db = get_db()
        res = db.table("conversations").insert({"id": conversation_id, "user_id": user_id, "title": title}).execute()
        if res.data and len(res.data) > 0:
            return res.data[0].get("id", conversation_id)
        return conversation_id
    except Exception:
        logger.exception("Failed to create conversation via Supabase fallback")

    raise HTTPException(status_code=500, detail="Failed to create conversation")


def _touch_conversation_updated_at(conversation_id: str, sql_session=None) -> None:
    now = datetime.now(timezone.utc)
    if sql_session is not None:
        try:
            sql_session.execute(
                text("UPDATE conversations SET updated_at = :updated_at WHERE id = :id"),
                {"updated_at": now, "id": conversation_id},
            )
            return
        except Exception:
            logger.warning("Failed to update conversation timestamp using provided SQL session", exc_info=True)

    if has_sql():
        try:
            with get_sql_session() as session:
                session.execute(
                    text("UPDATE conversations SET updated_at = :updated_at WHERE id = :id"),
                    {"updated_at": now, "id": conversation_id},
                )
            return
        except Exception:
            logger.warning("Failed to update conversation timestamp via SQL", exc_info=True)

    try:
        db = get_db()
        db.table("conversations").update({"updated_at": now.isoformat()}).eq("id", conversation_id).execute()
    except Exception:
        logger.warning("Failed to update conversation timestamp via Supabase", exc_info=True)


def _hydrate_history_row(row: dict) -> dict:
    content = row.get("content")
    if not content and row.get("content_encrypted"):
        try:
            content = decrypt_text(row.get("content_encrypted"))
        except Exception:
            content = ""

    metadata = row.get("metadata")
    if not isinstance(metadata, dict):
        try:
            metadata = json.loads(metadata) if isinstance(metadata, str) else {}
        except json.JSONDecodeError:
            metadata = {}
    if not metadata and row.get("metadata_encrypted"):
        try:
            decrypted = decrypt_text(row.get("metadata_encrypted"))
            metadata = json.loads(decrypted) if decrypted else {}
        except Exception:
            metadata = {}

    timestamp = iso_with_utc(row.get("created_at") or datetime.now(timezone.utc).isoformat())
    return {
        "id": str(row.get("id")),
        "role": row.get("role") or "assistant",
        "content": content or "",
        "timestamp": timestamp,
        "created_at": timestamp,
        "metadata": metadata or {},
        "importance_score": float(row.get("importance_score") or 0.0),
    }


def _select_history_page(session, conversation_id: str, limit: int, before: str | None):
    result = session.execute(
        text(
            """
            SELECT * FROM messages
            WHERE conversation_id = :cid
              AND (
                :before IS NULL OR (created_at, CAST(id AS TEXT)) < (
                  SELECT created_at, CAST(id AS TEXT) FROM messages
                  WHERE CAST(id AS TEXT) = :before AND conversation_id = :cid
                )
              )
            ORDER BY created_at DESC, CAST(id AS TEXT) DESC
            LIMIT :fetch_limit
            """
        ),
        {"cid": conversation_id, "before": before, "fetch_limit": limit + 1},
    )
    rows = result.mappings().all()
    has_more = len(rows) > limit
    page = rows[:limit]
    page.reverse()
    return page, has_more


async def _prepare_stream_context(
    user_id: str,
    message: str,
    conversation_id: str,
    sql_session=None,
) -> tuple[dict, list[dict], list[dict]]:
    identity = orchestrator.identity.get_identity(user_id, sql_session=sql_session) if sql_session is not None else orchestrator.identity.get_identity(user_id)
    memories: list[dict] = []
    try:
        memories = await asyncio.wait_for(
            orchestrator.memory.retrieve_context(
                user_id=user_id,
                query=message,
                limit=5,
                strategy="hybrid",
                conversation_id=conversation_id,
                sql_session=sql_session,
            ),
            timeout=0.9,
        )
    except asyncio.TimeoutError:
        logger.warning("Context retrieval timed out for user %s", user_id)
    except Exception:
        logger.exception("Context retrieval failed during streaming for user %s", user_id)
    recent_turns = await fetch_recent_turns(conversation_id, sql_session=sql_session)
    return identity, memories, recent_turns


def _fire_and_forget(coro: asyncio.Future, label: str, user_id: str) -> None:
    task = asyncio.create_task(coro)

    def _done_callback(done_task: asyncio.Task) -> None:
        try:
            done_task.result()
        except Exception:
            logger.exception("%s failed for user %s", label, user_id)

    task.add_done_callback(_done_callback)


async def _background_stream_postprocess(
    user_id: str,
    message: str,
    response: str,
    conversation_id: str,
    idempotency_key: str | None = None,
    user_msg_id: str | None = None,
    importance: float | None = None,
) -> None:
    try:
        await orchestrator.memory.store_conversation(
            user_id=user_id,
            role="user",
            content=message,
            conversation_id=conversation_id,
            message_id=user_msg_id,
            metadata={
                "logged_at": datetime.now(timezone.utc).isoformat(),
                "importance": importance if importance is not None else 0.5,
                "memory_tier": chat_tier_for(importance if importance is not None else 0.5),
            },
            idempotency_key=idempotency_key,
        )
        await orchestrator.memory.store_conversation(
            user_id=user_id,
            role="assistant",
            content=response,
            conversation_id=conversation_id,
            metadata={"importance": 0.2, "memory_tier": chat_tier_for(0.2)},
            idempotency_key=f"{idempotency_key}:assistant" if idempotency_key else None,
        )
    except Exception:
        logger.exception("Background memory persistence failed for user %s", user_id)

    try:
        await asyncio.to_thread(
            analyze_reflection.delay,
            user_id,
            {"user": message, "assistant": response},
            user_msg_id,
            message,
        )
        await asyncio.to_thread(publish_event, user_id, {"type": "reflection.queued"})
    except Exception:
        logger.exception("Failed to queue background reflection for user %s", user_id)

    try:
        conflicts = await orchestrator.identity.detect_conflicts(user_id, message)
        if conflicts:
            await asyncio.to_thread(publish_event, user_id, {"type": "identity.conflict", "payload": conflicts})
    except Exception:
        logger.exception("Background conflict detection failed for user %s", user_id)


async def _store_stream_user_message(
    user_id: str,
    message: str,
    conversation_id: str,
    user_msg_id: str,
    idempotency_key: str | None,
    importance: float,
) -> None:
    await orchestrator.memory.store_conversation(
        user_id=user_id,
        role="user",
        content=message,
        conversation_id=conversation_id,
        message_id=user_msg_id,
        metadata={
            "logged_at": datetime.now(timezone.utc).isoformat(),
            "importance": importance,
            "memory_tier": chat_tier_for(importance),
        },
        idempotency_key=idempotency_key,
    )


async def _store_stream_facts(user_id: str, facts, source_message_id: str) -> None:
    if not facts:
        return
    await asyncio.to_thread(FactStore().upsert_facts, user_id, facts, source_message_id)



@router.post("/", response_model=ChatResponse)
async def send_message(request: ChatRequest, user_id: str = Depends(get_current_user_id)):
    conversation_id = request.conversation_id
    idempotency_key = request.idempotency_key

    if conversation_id:
        _validate_conversation_owner(conversation_id, user_id)

    reservation = _MessageReservation(await _enforce_message_rate_limit(user_id))
    try:
        use_sql = has_sql()
        if not conversation_id:
            conversation_id = _create_conversation_with_fallback(user_id, make_conversation_title(request.message))
        with get_sql_session() if use_sql else nullcontext() as session:
            try:
                result = await orchestrator.handle_message(
                    user_id=user_id,
                    message=request.message,
                    conversation_id=conversation_id,
                    idempotency_key=idempotency_key,
                    sql_session=session,
                )
            except Exception:
                logger.exception("Chat request failed")
                result = {"response": "Fallback response.", "generation_failed": True}

            _touch_conversation_updated_at(conversation_id, sql_session=session)

        reply = ChatResponse(
            response=result.get("response") or "",
            conversation_id=conversation_id,
            insights=result.get("insights"),
            conflicts=result.get("conflicts"),
        )
        if reply.response.strip() and not result.get("generation_failed"):
            reservation.commit()
        return reply
    finally:
        await reservation.release()


class _ChatStream(StreamingResponse):
    def __init__(self, events, reservation: _MessageReservation):
        super().__init__(events, media_type="text/event-stream")
        self.reservation = reservation

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            # A cancelled header write can skip both the generator and background tasks.
            await self.reservation.release()


@router.post("/stream")
async def stream_message(request: ChatRequest, user_id: str = Depends(get_current_user_id)):
    conversation_id = request.conversation_id
    if conversation_id:
        _validate_conversation_owner(conversation_id, user_id)

    reservation = _MessageReservation(await _enforce_message_rate_limit(user_id))
    try:
        return await _prepare_chat_stream(request, user_id, reservation)
    except BaseException:
        # Preparation failed or was cancelled before the stream took ownership.
        await reservation.release()
        raise


async def _prepare_chat_stream(request: ChatRequest, user_id: str, reservation: _MessageReservation):
    conversation_id = request.conversation_id
    identity = {}
    memories: list[dict] = []
    prepared_with_sql = False

    if has_sql():
        try:
            with get_sql_session() as session:
                if not conversation_id:
                    conversation_id = _create_conversation_with_fallback(user_id, make_conversation_title(request.message), sql_session=session)
                identity, memories, recent_turns = await _prepare_stream_context(user_id, request.message, conversation_id, sql_session=session)
                prepared_with_sql = True
                _touch_conversation_updated_at(conversation_id, sql_session=session)
        except Exception:
            logger.exception("Streaming prep via SQL failed; falling back")

    if not prepared_with_sql:
        if not conversation_id:
            conversation_id = _create_conversation_with_fallback(user_id, make_conversation_title(request.message))
        identity, memories, recent_turns = await _prepare_stream_context(user_id, request.message, conversation_id)
        _touch_conversation_updated_at(conversation_id)

    user_msg_id = str(uuid4())
    heuristic_facts = []
    try:
        heuristic_facts = score_message_heuristic(request.message)
    except Exception:
        logger.exception("Importance scoring failed for user %s", user_id)
    known_facts = []
    try:
        known_facts = await asyncio.to_thread(FactStore().list_top, user_id, 8, request.message)
    except Exception:
        logger.exception("Known-fact retrieval failed for user %s", user_id)
    _fire_and_forget(_store_stream_facts(user_id, heuristic_facts, user_msg_id), "store_stream_facts", user_id)
    importance = max((fact.importance for fact in heuristic_facts), default=0.1)

    async def event_generator():
        chunks: list[str] = []
        try:
            try:
                async for chunk in orchestrator.llm.stream_chat(
                    context={"identity": identity, "memories": memories, "patterns": {}, "known_facts": known_facts, "recent_turns": recent_turns},
                    user_message=request.message,
                    identity=identity,
                ):
                    if not chunk:
                        continue
                    event = f"data: {json.dumps({'chunk': chunk})}\n\n"
                    chunks.append(chunk)
                    if chunk.strip():
                        # Commit BEFORE yielding. A disconnect or error after the
                        # first reply token must never refund a partial answer.
                        reservation.commit()
                    yield event
            finally:
                # A busy notice, error event or empty stream is not a reply.
                await reservation.release()
        except QuotaExhausted:
            logger.info("Gemini quota exhausted for user %s; returning busy reply", user_id)
            _fire_and_forget(
                _store_stream_user_message(
                    user_id=user_id,
                    message=request.message,
                    conversation_id=conversation_id,
                    user_msg_id=user_msg_id,
                    idempotency_key=request.idempotency_key,
                    importance=importance,
                ),
                "store_busy_user_message",
                user_id,
            )
            yield f"data: {json.dumps({'chunk': BUSY_REPLY})}\n\n"
            yield f"data: {json.dumps({'done': True, 'conversation_id': conversation_id})}\n\n"
            return
        except Exception as exc:
            logger.exception("Streaming response failed for user %s", user_id)
            yield f"data: {json.dumps({'error': _sanitize_error(exc)})}\n\n"
            return

        if not chunks:
            logger.warning("Stream produced no chunks for user %s", user_id)
        response_text = "".join(chunks).strip()
        if response_text and not _has_sentence_ending(response_text):
            completion = await orchestrator.llm.complete_sentence(response_text, identity)
            if completion:
                separator = "" if response_text.endswith((" ", "\n")) or completion.startswith(tuple(".,!?;:\u2026\u0964")) else " "
                appended = f"{separator}{completion}"
                chunks.append(appended)
                yield f"data: {json.dumps({'chunk': appended})}\n\n"
                response_text = "".join(chunks).strip()
        if not response_text:
            response_text = "I'm taking a little longer than usual. Please try again in a moment."
        if not _has_sentence_ending(response_text):
            # ponytail: punctuation is the last-resort guard when continuation is unavailable.
            # ceiling: it cannot repair missing prose; upgrade: retry the provider continuation.
            logger.warning("Reply still lacked sentence punctuation for user %s", user_id)
            chunks.append(".")
            yield f"data: {json.dumps({'chunk': '.'})}\n\n"
            response_text = f"{response_text}."
        _fire_and_forget(
            _background_stream_postprocess(
                user_id=user_id,
                message=request.message,
                response=response_text,
                conversation_id=conversation_id,
                idempotency_key=request.idempotency_key,
                user_msg_id=user_msg_id,
                importance=importance,
            ),
            "background_stream_postprocess",
            user_id,
        )
        yield f"data: {json.dumps({'done': True, 'conversation_id': conversation_id})}\n\n"

    return _ChatStream(event_generator(), reservation)


@router.get("/events/stream")
async def stream_events(
    request: Request,
    since: str | None = Query(None),
    last_event_id: str | None = Header(None),
    user_id: str = Depends(get_current_user_id),
):
    async def event_generator():
        client = aioredis.from_url(settings.REDIS_URL, decode_responses=True, socket_connect_timeout=1, socket_timeout=20)
        pubsub = client.pubsub()
        try:
            channel = f"events:{user_id}"
            await pubsub.subscribe(channel)
            if last_event_id or since:
                backlog = await client.lrange(f"events_backlog:{user_id}", -10, -1)
                for event in backlog:
                    yield f"data: {event}\n\n"
            while not await request.is_disconnected():
                message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=15.0)
                if message and message.get("data"):
                    yield f"data: {message['data']}\n\n"
                else:
                    yield ": keep-alive\n\n"
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("Chat event subscription failed for user %s", user_id, exc_info=True)
        finally:
            try:
                await pubsub.unsubscribe(f"events:{user_id}")
            except Exception:
                pass
            try:
                await pubsub.close()
            except Exception:
                pass
            await client.close()

    return StreamingResponse(event_generator(), media_type="text/event-stream")


@router.get("/conversations")
def list_conversations(user_id: str = Depends(get_current_user_id)):
    if has_sql():
        with get_sql_session() as session:
            result = session.execute(
                text(
                    """
                    SELECT c.id, c.title, c.is_pinned, c.created_at, c.updated_at, COUNT(m.id) AS message_count
                    FROM conversations c
                    LEFT JOIN messages m ON m.conversation_id = c.id
                    WHERE c.user_id = :user_id AND (c.is_deleted = false OR c.is_deleted IS NULL)
                    GROUP BY c.id, c.title, c.is_pinned, c.created_at, c.updated_at
                    ORDER BY c.updated_at DESC
                    """
                ),
                {"user_id": user_id},
            )
            rows = []
            for row in result.mappings().all():
                item = dict(row)
                item["created_at"] = iso_with_utc(item.get("created_at"))
                item["updated_at"] = iso_with_utc(item.get("updated_at"))
                rows.append(item)
            return rows
    db = get_db()
    response = (
        db.table("conversations")
        .select("id, title, is_pinned, created_at, updated_at")
        .eq("user_id", user_id)
        .eq("is_deleted", False)
        .order("updated_at", desc=True)
        .execute()
    )
    return [
        {
            **row,
            "created_at": iso_with_utc(row.get("created_at")),
            "updated_at": iso_with_utc(row.get("updated_at")),
            "message_count": 0,
        }
        for row in (response.data or [])
    ]


@router.get("/history")
def get_chat_history(
    conversation_id: str,
    response: Response,
    limit: int = Query(50, ge=1, le=200),
    before: str | None = None,
    user_id: str = Depends(get_current_user_id),
):
    if before is not None:
        try:
            UUID(before)
        except (AttributeError, TypeError, ValueError):
            raise HTTPException(status_code=422, detail="before must be a message id")

    _validate_conversation_owner(conversation_id, user_id)

    if has_sql():
        with get_sql_session() as session:
            if before is not None:
                cursor_exists = session.execute(
                    text(
                        """
                        SELECT 1 FROM messages
                        WHERE conversation_id = :conversation_id
                          AND CAST(id AS TEXT) = :before
                        LIMIT 1
                        """
                    ),
                    {"conversation_id": conversation_id, "before": before},
                ).scalar()
                if cursor_exists is None:
                    raise HTTPException(status_code=422, detail="unknown cursor")
            page, has_more = _select_history_page(session, conversation_id, limit, before)
        response.headers["X-Has-More"] = str(has_more).lower()
        return [_hydrate_history_row(dict(row)) for row in page]
    if before is not None:
        db = get_db()
        cursor_exists = (
            db.table("messages")
            .select("id")
            .eq("conversation_id", conversation_id)
            .eq("id", before)
            .limit(1)
            .execute()
        )
        if not cursor_exists.data:
            raise HTTPException(status_code=422, detail="unknown cursor")
    response.headers["X-Has-More"] = "false"
    return []


@router.patch("/conversations/{conversation_id}/title")
def update_title(conversation_id: str, payload: TitleUpdate, user_id: str = Depends(get_current_user_id)):
    _validate_conversation_owner(conversation_id, user_id)
    now = datetime.now(timezone.utc).isoformat()
    if has_sql():
        with get_sql_session() as session:
            session.execute(
                text("UPDATE conversations SET title = :title, updated_at = :now WHERE id = :cid"),
                {"title": payload.title, "cid": conversation_id, "now": now}
            )
            return {"status": "success", "title": payload.title}
    db = get_db()
    db.table("conversations").update({"title": payload.title, "updated_at": now}).eq("id", conversation_id).execute()
    return {"status": "success", "title": payload.title}


@router.patch("/conversations/{conversation_id}/pin")
def update_pin(conversation_id: str, payload: PinUpdate, user_id: str = Depends(get_current_user_id)):
    _validate_conversation_owner(conversation_id, user_id)
    now = datetime.now(timezone.utc).isoformat()
    if has_sql():
        with get_sql_session() as session:
            session.execute(
                text("UPDATE conversations SET is_pinned = :pinned, updated_at = :now WHERE id = :cid"),
                {"pinned": bool(payload.pinned), "cid": conversation_id, "now": now},
            )
    else:
        get_db().table("conversations").update({"is_pinned": payload.pinned, "updated_at": now}).eq("id", conversation_id).execute()
    return {"status": "success", "pinned": payload.pinned}


@router.delete("/conversations")
def clear_all_conversations(user_id: str = Depends(get_current_user_id)):
    """Clear out all past conversations for the user."""
    now = datetime.now(timezone.utc).isoformat()
    if has_sql():
        with get_sql_session() as session:
            session.execute(
                text("UPDATE conversations SET is_deleted = :deleted, updated_at = :now WHERE user_id = :user_id"),
                {"user_id": user_id, "now": now, "deleted": True},
            )
            return {"status": "success", "cleared": True}
    db = get_db()
    db.table("conversations").update({"is_deleted": True, "updated_at": now}).eq("user_id", user_id).execute()
    return {"status": "success", "cleared": True}


@router.delete("/conversations/{conversation_id}")
def delete_conversation(conversation_id: str, user_id: str = Depends(get_current_user_id)):
    _validate_conversation_owner(conversation_id, user_id)
    now = datetime.now(timezone.utc).isoformat()
    if has_sql():
        with get_sql_session() as session:
            session.execute(
                text("UPDATE conversations SET is_deleted = :deleted, updated_at = :now WHERE id = :cid"),
                {"cid": conversation_id, "now": now, "deleted": True},
            )
    else:
        get_db().table("conversations").update({"is_deleted": True, "updated_at": now}).eq("id", conversation_id).execute()
    return {"status": "success"}


# ---------------------------------------------------------------------------
# Mind Sanctuary: Grounding, Mental Health & Evolving Persona API
# ---------------------------------------------------------------------------

@router.get("/sanctuary/persona")
def get_sanctuary_persona(user_id: str = Depends(get_current_user_id)):
    """
    Synthesizes a holistic 'Who You Are' living mirror, tracking core anchors,
    current life season, active open loops, and cognitive clarity barometer.
    """
    from app.services.identity_engine import IdentityEngine
    engine = IdentityEngine()
    identity = engine.get_identity(user_id)

    def _get_val(field, default=None):
        if isinstance(identity, dict):
            return identity.get(field, default)
        return getattr(identity, field, default)

    open_loops = _get_val("open_loops", []) or []
    unresolved_loops = [l for l in open_loops if isinstance(l, dict) and l.get("status") != "resolved"]
    unresolved_count = len(unresolved_loops)

    emotions = _get_val("emotions", []) or []
    latest_emotion = emotions[-1] if emotions else None
    primary_emotion = latest_emotion.get("primary_emotion") if isinstance(latest_emotion, dict) else None
    intensity = latest_emotion.get("intensity") if isinstance(latest_emotion, dict) else None

    user_msg_count = 0
    messages_last_7d = 0
    average_emotion_intensity = 0.0
    if has_sql():
        now = datetime.now(timezone.utc)
        cutoff_14d = now - timedelta(days=14)
        cutoff_7d = now - timedelta(days=7)
        with get_sql_session() as session:
            user_msg_count = session.execute(
                text(
                    """
                    SELECT COUNT(*)
                    FROM messages
                    WHERE user_id = :user_id AND role = 'user'
                      AND (delete_at IS NULL OR delete_at > :now)
                      AND created_at >= :cutoff
                    """
                ),
                {"user_id": user_id, "now": now, "cutoff": cutoff_14d},
            ).scalar_one()
            messages_last_7d = session.execute(
                text(
                    """
                    SELECT COUNT(*)
                    FROM messages
                    WHERE user_id = :user_id AND role = 'user'
                      AND (delete_at IS NULL OR delete_at > :now)
                      AND created_at >= :cutoff
                    """
                ),
                {"user_id": user_id, "now": now, "cutoff": cutoff_7d},
            ).scalar_one()
            average_emotion_intensity = session.execute(
                text(
                    """
                    SELECT COALESCE(AVG(intensity), 0)
                    FROM identity_emotions
                    WHERE user_id = :user_id AND created_at >= :cutoff
                    """
                ),
                {"user_id": user_id, "cutoff": cutoff_14d},
            ).scalar_one() or 0.0
    else:
        logger.warning("sanctuary clarity: supabase backend not supported")

    has_enough = user_msg_count >= settings.SANCTUARY_MIN_USER_MESSAGES
    clarity_score = None
    cognitive_load = None
    if has_enough:
        from app.services.clarity import compute_clarity

        clarity_score, cognitive_load = compute_clarity(
            unresolved_count,
            average_emotion_intensity,
            messages_last_7d,
        )

    values = _get_val("values", {}) or {}
    core_anchors = [
        {"label": key, "description": value}
        for key, value in values.items()
        if isinstance(key, str) and isinstance(value, str) and value.strip()
    ] if isinstance(values, dict) else []

    return {
        "status": "success",
        "user_id": user_id,
        "clarity_score": clarity_score,
        "cognitive_load": cognitive_load,
        "primary_emotion": primary_emotion,
        "emotional_intensity": intensity,
        "life_season": None,
        "core_anchors": core_anchors,
        "active_open_loops": unresolved_loops[:8],
        "beliefs": (_get_val("beliefs", []) or [])[:6],
        "patterns": (_get_val("patterns", []) or [])[:5],
        "conflicts": (_get_val("conflicts", []) or [])[:4],
        "grounding_recommendation": (
            "You have multiple unclosed cognitive loops demanding working memory. "
            "A 2-minute mind dump or parking unessential tasks until next week will immediately free up mental bandwidth."
            if unresolved_count > 2 else None
        ),
        "data_sufficiency": None if has_enough else {
            "user_messages": user_msg_count,
            "needed": settings.SANCTUARY_MIN_USER_MESSAGES,
        },
    }


@router.post("/sanctuary/checkin")
def post_sanctuary_checkin(payload: dict, user_id: str = Depends(get_current_user_id)):
    """
    Record an interactive mental health checkin with somatic grounding
    and open-loop cognitive decompression.
    """
    emotion = payload.get("emotion", "Grounded")
    notes = payload.get("notes", "")
    energy = payload.get("energy", "Balanced")

    now = datetime.now(timezone.utc)
    checkin_text = f"[Mental Health Check-in] Feeling {emotion} with {energy} energy. Note: {notes}" if notes else f"[Mental Health Check-in] Feeling {emotion} with {energy} energy."

    checkin_id = str(uuid4())
    from app.core.encryption import encrypt_text
    content_encrypted = encrypt_text(checkin_text)

    if has_sql():
        with get_sql_session() as session:
            session.execute(
                text(
                    """
                    INSERT INTO messages (id, user_id, role, content, content_encrypted, memory_tier, importance_score, created_at)
                    VALUES (:id, :user_id, 'user', :content, :content_encrypted, 'episodic', 0.9, :now)
                    """
                ),
                {
                    "id": checkin_id,
                    "user_id": user_id,
                    "content": checkin_text,
                    "content_encrypted": content_encrypted,
                    "now": now
                }
            )

    return {
        "status": "success",
        "message": "Grounding check-in preserved. Your nervous system anchor is set.",
        "recorded_at": now.isoformat(),
        "companion_reflection": f"I hear you. Acknowledging that you're feeling {emotion.lower()} is the first step toward releasing tension. Your thoughts are safely held in episodic storage."
    }
