import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from telethon import TelegramClient
from telethon.sessions import StringSession
from pytgcalls import PyTgCalls

state = {
    "telegram_session": "not_configured",
    "voice_transport": "not_started",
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
                me = await telegram_client.get_me()
                state.update(
                    telegram_session="connected",
                    voice_transport="initialized",
                    detail=f"Authenticated as Telegram user ID {me.id}. Voice transport initialized; call audio pipeline is not yet enabled.",
                )
        except Exception as exc:
            state.update(
                telegram_session="error",
                voice_transport="error",
                detail=f"Startup failed: {type(exc).__name__}: {str(exc)[:240]}",
            )
    else:
        state.update(
            telegram_session="not_configured",
            voice_transport="not_started",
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
