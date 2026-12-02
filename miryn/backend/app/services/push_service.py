"""Push notifications through Firebase Cloud Messaging (HTTP v1).

Off unless PUSH_ENABLED=true and FCM_SERVICE_ACCOUNT_JSON holds a Firebase
service account key (never logged, never stored in the database). Messages
carry fixed generic text only, so no chat or memory content ever reaches
Google or a lock screen. Every function fails quietly: a push problem must
never break the caller.
"""
import json
import logging
import os
from typing import List, Optional

from sqlalchemy import text

from app.core.database import get_sql_session, has_sql

logger = logging.getLogger(__name__)

MAX_TOKENS_PER_USER = 5
GENERIC_TITLE = "Miryn"
GENERIC_BODY = "Miryn has something for you."
_SCOPE = "https://www.googleapis.com/auth/firebase.messaging"


def push_enabled() -> bool:
    return os.getenv("PUSH_ENABLED", "").strip().lower() in {"1", "true", "yes"} and bool(
        os.getenv("FCM_SERVICE_ACCOUNT_JSON", "").strip()
    )


def register_token(user_id: str, token: str, platform: str = "android") -> bool:
    """Store a device token for the user. Keeps the newest MAX_TOKENS_PER_USER."""
    if not has_sql():
        return False
    with get_sql_session() as session:
        # A token belongs to one account: re-registering moves it.
        session.execute(
            text(
                """
                INSERT INTO push_tokens (user_id, token, platform)
                VALUES (:user_id, :token, :platform)
                ON CONFLICT (token) DO UPDATE
                SET user_id = EXCLUDED.user_id, platform = EXCLUDED.platform, last_seen_at = NOW()
                """
            ),
            {"user_id": user_id, "token": token, "platform": platform},
        )
        session.execute(
            text(
                """
                DELETE FROM push_tokens
                WHERE user_id = :user_id
                  AND id NOT IN (
                    SELECT id FROM push_tokens WHERE user_id = :user_id
                    ORDER BY last_seen_at DESC LIMIT :cap
                  )
                """
            ),
            {"user_id": user_id, "cap": MAX_TOKENS_PER_USER},
        )
        session.commit()
    return True


def remove_token(user_id: str, token: str) -> None:
    if not has_sql():
        return
    with get_sql_session() as session:
        session.execute(
            text("DELETE FROM push_tokens WHERE user_id = :user_id AND token = :token"),
            {"user_id": user_id, "token": token},
        )
        session.commit()


def remove_all_tokens(user_id: str) -> None:
    if not has_sql():
        return
    with get_sql_session() as session:
        session.execute(text("DELETE FROM push_tokens WHERE user_id = :user_id"), {"user_id": user_id})
        session.commit()


def _tokens_for(user_id: str) -> List[str]:
    with get_sql_session() as session:
        rows = session.execute(
            text(
                """
                SELECT t.token FROM push_tokens t
                JOIN users u ON u.id = t.user_id
                WHERE t.user_id = :user_id AND COALESCE(u.is_deleted, false) = false
                """
            ),
            {"user_id": user_id},
        )
        return [r[0] for r in rows.fetchall()]


def _access_token_and_project() -> Optional[tuple]:
    from google.oauth2 import service_account
    import google.auth.transport.requests as ga_requests

    info = json.loads(os.environ["FCM_SERVICE_ACCOUNT_JSON"])
    creds = service_account.Credentials.from_service_account_info(info, scopes=[_SCOPE])
    creds.refresh(ga_requests.Request())
    return creds.token, info["project_id"]


def send_checkin_push(user_id: str) -> int:
    """Send the generic check-in push to the user's devices. Returns how many
    messages FCM accepted. Never raises."""
    try:
        if not push_enabled() or not has_sql():
            return 0
        tokens = _tokens_for(user_id)
        if not tokens:
            return 0
        import requests

        access_token, project_id = _access_token_and_project()
        url = f"https://fcm.googleapis.com/v1/projects/{project_id}/messages:send"
        sent = 0
        for token in tokens:
            body = {"message": {"token": token, "notification": {"title": GENERIC_TITLE, "body": GENERIC_BODY}}}
            res = requests.post(
                url, json=body, headers={"Authorization": f"Bearer {access_token}"}, timeout=10
            )
            if res.status_code == 200:
                sent += 1
            elif res.status_code == 404 or "UNREGISTERED" in res.text.upper():
                remove_token(user_id, token)  # token is stale: the app was removed or reset
            else:
                logger.warning("FCM send failed with status %s", res.status_code)
        return sent
    except Exception as exc:  # never break outreach because of push
        logger.warning("Push send skipped: %s", type(exc).__name__)
        return 0
