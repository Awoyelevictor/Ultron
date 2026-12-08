import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from telethon import TelegramClient, events
import httpx
from telethon.sessions import StringSession
from pytgcalls import PyTgCalls

state = {
    "telegram_session": "not_configured",
    "voice_transport": "not_started",
    "messaging": "not_started",
    "detail": "Add the dedicated Telegram account credentials to enable the MTProto voice transport.",
}
telegram_client = None
voice_calls = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global telegram_client, voice_calls

    api_id = os.getenv("TG_API_ID")
    api_hash = os.getenv("TG_API_HASH")
    session_string = os.getenv("TG_SESSION_STRING")

    if api_id and api_hash and session_string:
        try:
            telegram_client = TelegramClient(
                StringSession(session_string),
                int(api_id),
                api_hash,
            )
            await telegram_client.connect()

            if not await telegram_client.is_user_authorized():
                state.update(
                    telegram_session="unauthorized",
                    voice_transport="not_started",
                    detail="The supplied Telegram session is not authorized. Generate a fresh session string.",
                )
            else:
                voice_calls = PyTgCalls(telegram_client)
                await voice_calls.start()
                owner_id = str(os.getenv("OWNER_TELEGRAM_ID", ""))
                brain_url = os.getenv(
                    "ULTRON_BRAIN_URL",
                    "https://ultron-telegram-ai.onrender.com/mtproto-message",
                )
                gateway_secret = os.getenv("ULTRON_GATEWAY_SECRET")

                if gateway_secret:
                    @telegram_client.on(events.NewMessage(incoming=True))
                    async def handle_incoming_message(event):
                        if not (event.is_private or event.is_group):
                            return

                        sender_id = str(event.sender_id or "")
                        chat_id = str(event.chat_id or "")
                        if not sender_id or not chat_id:
                            return

                        try:
                            sender = await event.get_sender()
                            chat = await event.get_chat()

                            # Ignore automated accounts; ULTRON should identify real participants.
                            if getattr(sender, "bot", False):
                                return

                            first_name = getattr(sender, "first_name", None) or ""
                            last_name = getattr(sender, "last_name", None) or ""
                            display_name = " ".join(
                                part for part in (first_name, last_name) if part
                            ).strip()
                            if not display_name:
                                display_name = getattr(sender, "title", None) or "Unknown Telegram user"

                            username = getattr(sender, "username", None) or ""
                            chat_type = "private" if event.is_private else "group"
                            chat_title = getattr(chat, "title", None) or ""

                            message_text = (event.raw_text or "").strip()
                            if not message_text or message_text.startswith("/"):
                                return

                            request_data = {
                                "sender_id": sender_id,
                                "chat_id": chat_id,
                                "chat_type": chat_type,
                                "chat_title": chat_title,
                                "sender": {
                                    "display_name": display_name,
                                    "username": username,
                                },
                                "text": message_text,
                            }

                            async with httpx.AsyncClient(timeout=100.0) as client:
                                response = await client.post(
                                    brain_url,
                                    headers={"x-ultron-gateway-secret": gateway_secret},
                                    json=request_data,
                                )
                                response.raise_for_status()
                                payload = response.json()

                            reply = payload.get("reply")
                            if reply:
                                for start in range(0, len(reply), 4000):
                                    await event.respond(reply[start:start + 4000])
                        except Exception as exc:
                            print(
                                f"Incoming Telegram message bridge failed: "
                                f"{type(exc).__name__}: {str(exc)[:200]}"
                            )
                            try:
                                await event.respond(
                                    "My connection to the brain is unavailable. Try again shortly."
                                )
                            except Exception:
                                pass

                me = await telegram_client.get_me()
                state.update(
                    telegram_session="connected",
                    voice_transport="initialized",
                    messaging="listening" if gateway_secret else "not_configured",
                    detail=(
                        f"Authenticated as Telegram user ID {me.id}. "
                        f"Incoming private and group messages are "
                        f"{'enabled' if gateway_secret else 'not configured'}; "
                        "speaker names and usernames are passed to ULTRON; "
                        "call audio pipeline is not yet enabled."
                    ),
                )
        except Exception as exc:
            state.update(
                telegram_session="error",
                voice_transport="error",
                messaging="error",
                detail=f"Startup failed: {type(exc).__name__}: {str(exc)[:240]}",
            )
    else:
        state.update(
            telegram_session="not_configured",
            voice_transport="not_started",
            messaging="not_started",
            detail="Waiting for TG_API_ID, TG_API_HASH, and TG_SESSION_STRING.",
        )

    yield

    if voice_calls:
        try:
            await voice_calls.stop()
        except Exception:
            pass
    if telegram_client:
        await telegram_client.disconnect()


app = FastAPI(title="ULTRON Voice Gateway", version="0.2.0", lifespan=lifespan)


@app.get("/")
async def root():
    return {
        "service": "ULTRON Voice Gateway",
        "status": "online",
        "purpose": "Dedicated MTProto transport for Telegram messaging and group voice chats",
        "setup": state,
    }


@app.get("/health")
async def health():
    return {"ok": True, "service": "ultron-voice-gateway"}


@app.get("/status")
async def status():
    return state
