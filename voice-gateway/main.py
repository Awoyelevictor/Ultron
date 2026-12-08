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
                owner_id = os.getenv("OWNER_TELEGRAM_ID")
                brain_url = os.getenv("ULTRON_BRAIN_URL", "https://ultron-telegram-ai.onrender.com/mtproto-message")
                gateway_secret = os.getenv("ULTRON_GATEWAY_SECRET")

                if owner_id and gateway_secret:
                    @telegram_client.on(events.NewMessage(incoming=True))
                    async def handle_owner_private_message(event):
                        if not event.is_private or event.sender_id != int(owner_id):
                            return
                        message_text = (event.raw_text or "").strip()
                        if not message_text or message_text.startswith("/"):
                            return
                        try:
                            async with httpx.AsyncClient(timeout=100.0) as client:
                                response = await client.post(
                                    brain_url,
                                    headers={"x-ultron-gateway-secret": gateway_secret},
                                    json={"sender_id": str(event.sender_id), "chat_id": str(event.chat_id), "chat_type": "private", "text": message_text},
                                )
                                response.raise_for_status()
                                payload = response.json()
                            reply = payload.get("reply")
                            if reply:
                                for start in range(0, len(reply), 4000):
                                    await event.respond(reply[start:start + 4000])
                        except Exception as exc:
                            print(f"Private message bridge failed: {type(exc).__name__}: {str(exc)[:200]}")
                            try:
                                await event.respond("My connection to the brain is unavailable. Try again shortly.")
                            except Exception:
                                pass

                me = await telegram_client.get_me()
                state.update(
                    telegram_session="connected",
                    voice_transport="initialized",
                    messaging="listening" if owner_id and gateway_secret else "not_configured",
                    detail=f"Authenticated as Telegram user ID {me.id}. Private messaging bridge is {'listening' if owner_id and gateway_secret else 'not configured'}; call audio pipeline is not yet enabled.",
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


app = FastAPI(title="ULTRON Voice Gateway", version="0.1.0", lifespan=lifespan)


@app.get("/")
async def root():
    return {
        "service": "ULTRON Voice Gateway",
        "status": "online",
        "purpose": "Dedicated MTProto transport for Telegram group voice chats",
        "setup": state,
    }


@app.get("/health")
async def health():
    return {"ok": True, "service": "ultron-voice-gateway"}


@app.get("/status")
async def status():
    return state
