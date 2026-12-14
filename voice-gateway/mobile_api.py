import logging
import os

import httpx
from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field

router = APIRouter(prefix="/mobile", tags=["mobile"])
log = logging.getLogger("ultron-mobile")

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
SONIVOX_URL = os.getenv("SONIVOX_BASE_URL", "https://sonivox.onrender.com").rstrip("/")
OPENROUTER_MODEL = os.getenv("OPENROUTER_MODEL", "openrouter/free")


class NotificationRequest(BaseModel):
    title: str = Field(default="", max_length=250)
    body: str = Field(default="", max_length=800)
    app_name: str = Field(default="An app", max_length=100)
    language: str = Field(default="eng", pattern="^(eng|yor|hau|ibo|ful|twi|swh|zul|sna|ewe|amh)$")
    roast_level: int = Field(default=3, ge=1, le=5)


def _authorize(token: str, has_provider_credentials: bool = False):
    expected = os.getenv("ULTRON_MOBILE_TOKEN", "")
    if token and expected and token == expected:
        return
    # Mobile clients authenticate with their own provider credentials over HTTPS.
    # The provider keys are used only for the current request and are never persisted.
    if not has_provider_credentials:
        raise HTTPException(status_code=401, detail="Missing device or provider credentials.")


@router.get("/health")
async def mobile_health():
    return {
        "ok": True,
        "service": "ultron-mobile",
        "openrouter_configured": bool(os.getenv("OPENROUTER_API_KEY")),
        "sonivox_configured": bool(os.getenv("SONIVOX_API_KEY")),
        "device_auth_configured": bool(os.getenv("ULTRON_MOBILE_TOKEN")),
    }


@router.get("/voices")
async def mobile_voices(
    x_ultron_mobile_token: str = Header(default=""),
    x_sonivox_api_key: str = Header(default=""),
):
    _authorize(x_ultron_mobile_token, bool(x_sonivox_api_key.strip()))
    key = x_sonivox_api_key.strip() or os.getenv("SONIVOX_API_KEY", "")
    if not key:
        raise HTTPException(status_code=503, detail="SONIVOX API key is not configured.")
    async with httpx.AsyncClient(timeout=25.0) as client:
        response = await client.get(
            f"{SONIVOX_URL}/v1/voices",
            headers={"Authorization": f"Bearer {key}"},
        )
    if response.status_code >= 400:
        log.warning("SONIVOX voice listing failed: HTTP %s", response.status_code)
        raise HTTPException(status_code=502, detail="SONIVOX could not list your saved voices.")
    return response.json()


@router.post("/notify")
async def process_notification(
    data: NotificationRequest,
    x_ultron_mobile_token: str = Header(default=""),
    x_openrouter_api_key: str = Header(default=""),
    x_sonivox_api_key: str = Header(default=""),
):
    _authorize(x_ultron_mobile_token, bool(x_openrouter_api_key.strip() and x_sonivox_api_key.strip()))
    # Keys supplied by the user's encrypted Android app are used for this
    # request only. Render environment keys remain supported as server defaults.
    ai_key = x_openrouter_api_key.strip() or os.getenv("OPENROUTER_API_KEY", "")
    voice_key = x_sonivox_api_key.strip() or os.getenv("SONIVOX_API_KEY", "")
    if not ai_key:
        raise HTTPException(status_code=503, detail="OpenRouter API key is not configured.")
    if not voice_key:
        raise HTTPException(status_code=503, detail="SONIVOX API key is not configured.")
    notification = " | ".join(
        part.strip() for part in (data.title, data.body) if part.strip()
    )
    if not notification:
        raise HTTPException(status_code=400, detail="Notification is empty.")

    roast = {
        1: "Use mild dry wit.",
        2: "Use light sarcasm.",
        3: "Use ULTRON's normal sharp, sarcastic personality.",
        4: "Use stronger playful sarcasm, but remain respectful.",
        5: "Use savage but harmless banter. Never insult the user's identity or worth.",
    }[data.roast_level]
    system_prompt = (
        "You are ULTRON, a blunt, witty, sarcastic personal assistant. "
        "Turn the supplied phone notification into a short spoken announcement. "
        "Preserve important facts accurately. Do not invent details or reply to the sender. "
        "Do not read URLs, tracking codes, or long IDs aloud. Use one or two natural sentences, "
        "at most 35 words. Be serious for emergencies, security alerts, medical alerts, "
        "or distressing messages. " + roast
    )
    user_prompt = (
        f"App: {data.app_name}\nNotification: {notification}\n"
        f"Write the spoken announcement in language code {data.language}."
    )

    async with httpx.AsyncClient(timeout=100.0) as client:
        ai_response = await client.post(
            OPENROUTER_URL,
            headers={
                "Authorization": f"Bearer {ai_key}",
                "Content-Type": "application/json",
                "X-Title": "ULTRON Android",
            },
            json={
                "model": OPENROUTER_MODEL,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                "temperature": 0.6,
                "max_tokens": 120,
            },
        )
        if ai_response.status_code >= 400:
            log.warning("OpenRouter failed: HTTP %s", ai_response.status_code)
            raise HTTPException(status_code=502, detail="ULTRON's AI brain could not process this notification.")
        try:
            spoken_text = ai_response.json()["choices"][0]["message"]["content"].strip()
        except (KeyError, IndexError, TypeError, ValueError):
            raise HTTPException(status_code=502, detail="OpenRouter returned an unexpected response.")
        if not spoken_text:
            raise HTTPException(status_code=502, detail="ULTRON's AI brain returned an empty response.")

        voice_id = os.getenv("SONIVOX_VOICE_ID", "")
        if not voice_id:
            voices_response = await client.get(
                f"{SONIVOX_URL}/v1/voices",
                headers={"Authorization": f"Bearer {voice_key}"},
            )
            if voices_response.status_code >= 400:
                log.warning("SONIVOX voice lookup failed: HTTP %s", voices_response.status_code)
                raise HTTPException(status_code=502, detail="SONIVOX could not load your saved voice profiles.")
            voices = voices_response.json().get("voices", [])
            if not voices:
                raise HTTPException(status_code=409, detail="No saved SONIVOX voice profile exists for this API key.")
            voice_id = voices[0]["id"]

        speech_response = await client.post(
            f"{SONIVOX_URL}/v1/speech",
            headers={
                "Authorization": f"Bearer {voice_key}",
                "Content-Type": "application/json",
            },
            json={"text": spoken_text[:1000], "voice_id": voice_id, "lang": data.language},
        )
        if speech_response.status_code >= 400:
            log.warning("SONIVOX speech failed: HTTP %s", speech_response.status_code)
            raise HTTPException(status_code=502, detail="SONIVOX could not generate the spoken announcement.")
        speech = speech_response.json()

    return {
        "speech_text": spoken_text,
        "audio_url": speech.get("audio_url"),
        "duration_ms": speech.get("duration_ms"),
        "language": data.language,
    }
