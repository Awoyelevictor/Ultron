import os
import re
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI
from telethon import TelegramClient, events
import httpx
from telethon.sessions import StringSession
from pytgcalls import PyTgCalls

pending_outbound_messages = {}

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

                            # Owner-only outbound messaging through ULTRON's dedicated Telegram identity.
                            if event.is_private and sender_id == owner_id and message_text:
                                pending_key = (chat_id, sender_id)
                                pending = pending_outbound_messages.get(pending_key)
                                if pending and time.time() - pending.get("created_at", 0) > 600:
                                    pending_outbound_messages.pop(pending_key, None)
                                    pending = None
                                normalized_private = " ".join(message_text.lower().split())
                                if pending and normalized_private in ("confirm send", "confirm", "send it"):
                                    try:
                                        await telegram_client.send_message(pending["user_id"], pending["message"])
                                        pending_outbound_messages.pop(pending_key, None)
                                        await event.respond("Message sent to " + pending["label"] + ".")
                                    except Exception as send_error:
                                        pending_outbound_messages.pop(pending_key, None)
                                        print(f"Outbound Telegram send failed: {type(send_error).__name__}: {str(send_error)[:180]}")
                                        await event.respond("Telegram could not deliver that message. The recipient may have privacy restrictions or may not be reachable.")
                                    return
                                if pending and normalized_private in ("cancel", "cancel send", "cancel message"):
                                    pending_outbound_messages.pop(pending_key, None)
                                    await event.respond("Pending message cancelled.")
                                    return
                                match = re.search(
                                    r"(?:message|text|tell|send\s+(?:a\s+)?message\s+to)\s+(?:(?:him|her|them|this\s+person|this\s+contact)\s+)?(?:at\s+)?(\+?\d[\d\s().-]{7,}\d)\s+(?:and\s+say|saying|say|:)\s+(.+)$",
                                    message_text, re.IGNORECASE
                                )
                                if match:
                                    phone = re.sub(r"[^+\d]", "", match.group(1))
                                    body = match.group(2).strip()
                                    if not phone.startswith("+") or len(re.sub(r"\D", "", phone)) < 10 or len(body) < 1:
                                        await event.respond("Use an international phone number and include the exact message you want sent.")
                                        return
                                    try:
                                        recipient = None
                                        try:
                                            recipient = await telegram_client.get_entity(phone)
                                        except Exception:
                                            from telethon.tl.types import InputPhoneContact
                                            client_id = int.from_bytes(os.urandom(8), "big") & ((1 << 63) - 1)
                                            imported = await telegram_client.import_contacts([
                                                InputPhoneContact(client_id=client_id, phone=phone, first_name="Telegram contact", last_name="")
                                            ])
                                            if imported.users:
                                                recipient = imported.users[0]
                                        if not recipient:
                                            await event.respond("I couldn't resolve that number to a Telegram account. Save the number in my Telegram contacts first, then try again.")
                                            return
                                        if getattr(recipient, "bot", False) or getattr(recipient, "deleted", False):
                                            await event.respond("That contact is not a reachable personal Telegram account.")
                                            return
                                        me = await telegram_client.get_me()
                                        if int(recipient.id) == int(me.id):
                                            await event.respond("Messaging myself? Even I have standards.")
                                            return
                                        first = getattr(recipient, "first_name", "") or ""
                                        last = getattr(recipient, "last_name", "") or ""
                                        label = (" ".join(part for part in (first, last) if part).strip()
                                                 or ("@" + recipient.username if getattr(recipient, "username", None) else str(recipient.id)))
                                        pending_outbound_messages[pending_key] = {
                                            "user_id": int(recipient.id), "message": body[:4000],
                                            "label": label, "created_at": time.time()
                                        }
                                        await event.respond(
                                            "I found " + label + ".\n\nMessage to send:\n" + body[:3500]
                                            + "\n\nReply CONFIRM SEND to deliver it, or CANCEL to discard."
                                        )
                                    except Exception as lookup_error:
                                        print(f"Telegram contact lookup failed: {type(lookup_error).__name__}: {str(lookup_error)[:180]}")
                                        await event.respond("I couldn't resolve that phone number. Check the country code and whether the number is registered on Telegram.")
                                    return

                            # Natural-language group administration. The requester and
                            # ULTRON's Telegram account are checked against live Telegram
                            # permissions; message text alone never grants authority.
                            if event.is_group and message_text:
                                normalized = " ".join(message_text.lower().split())
                                action = None
                                if any(term in normalized for term in (
                                    "remove this person", "remove this user", "kick this person",
                                    "kick this user", "remove him", "remove her", "kick him",
                                    "kick her", "remove this member", "kick this member"
                                )):
                                    action = "remove"
                                elif any(term in normalized for term in (
                                    "delete that message", "delete this message", "remove that message",
                                    "remove this message", "delete the message"
                                )):
                                    action = "delete"
                                elif any(term in normalized for term in (
                                    "pin this message", "pin that message", "pin this announcement",
                                    "pin the message", "pin this"
                                )):
                                    action = "pin"

                                # Keep the existing explicit commands working too.
                                if normalized.startswith("/ultron"):
                                    command = normalized.split(maxsplit=1)[1] if len(normalized.split(maxsplit=1)) > 1 else "help"
                                    if command in ("delete", "pin", "remove", "kick"):
                                        action = "remove" if command in ("remove", "kick") else command
                                    elif command in ("help", "admin"):
                                        actor = await event.get_sender()
                                        actor_permissions = await telegram_client.get_permissions(chat, actor)
                                        me = await telegram_client.get_me()
                                        me_permissions = await telegram_client.get_permissions(chat, me)
                                        actor_admin = bool(getattr(actor_permissions, "is_admin", False) or getattr(actor_permissions, "is_creator", False))
                                        me_admin = bool(getattr(me_permissions, "is_admin", False) or getattr(me_permissions, "is_creator", False))
                                        await event.respond(
                                            ("You are a group administrator. " if actor_admin else "You are not a group administrator. ")
                                            + ("I have administrator status." if me_admin else "I do not have administrator status.")
                                            + "\nYou can speak naturally. Reply to a member and ask me to remove them, or reply to a message and ask me to delete or pin it."
                                        )
                                        return
                                    else:
                                        await event.respond("That admin action is not supported yet.")
                                        return

                                if action:
                                    try:
                                        actor = await event.get_sender()
                                        actor_permissions = await telegram_client.get_permissions(chat, actor)
                                        me = await telegram_client.get_me()
                                        me_permissions = await telegram_client.get_permissions(chat, me)
                                        actor_is_creator = bool(getattr(actor_permissions, "is_creator", False))
                                        me_is_creator = bool(getattr(me_permissions, "is_creator", False))
                                        actor_is_admin = bool(getattr(actor_permissions, "is_admin", False) or actor_is_creator)
                                        me_is_admin = bool(getattr(me_permissions, "is_admin", False) or me_is_creator)

                                        if not actor_is_admin:
                                            await event.respond("Nice try. Telegram does not list you as a group administrator.")
                                            return
                                        if not me_is_admin:
                                            await event.respond("I need administrator status before I can do that.")
                                            return

                                        def has_rights(permissions, right_name, is_creator):
                                            if is_creator:
                                                return True
                                            rights = getattr(permissions, "admin_rights", None)
                                            return bool(getattr(rights, right_name, False))

                                        required_right = {
                                            "remove": "ban_users",
                                            "delete": "delete_messages",
                                            "pin": "pin_messages",
                                        }[action]
                                        if not has_rights(actor_permissions, required_right, actor_is_creator):
                                            await event.respond("Your Telegram admin role does not include permission to " + action + " members/messages.")
                                            return
                                        if not has_rights(me_permissions, required_right, me_is_creator):
                                            await event.respond("I have admin status, but Telegram has not granted me the specific permission to " + action + ".")
                                            return

                                        if not event.is_reply:
                                            await event.respond("Reply to the member or message you mean, then tell me naturally what to do.")
                                            return

                                        target_message = await event.get_reply_message()
                                        if action == "delete":
                                            await telegram_client.delete_messages(chat, [target_message.id])
                                            await event.respond("Message deleted.")
                                        elif action == "pin":
                                            await telegram_client.pin_message(chat, target_message, notify=False)
                                            await event.respond("Pinned.")
                                        elif action == "remove":
                                            target_user = await target_message.get_sender()
                                            if not target_user or getattr(target_user, "bot", False):
                                                await event.respond("I couldn't identify a removable member from that reply.")
                                                return
                                            target_permissions = await telegram_client.get_permissions(chat, target_user)
                                            if getattr(target_permissions, "is_admin", False) or getattr(target_permissions, "is_creator", False):
                                                await event.respond("That member is also an administrator. I won't remove another admin.")
                                                return
                                            # Kick (not permanent ban): ban then immediately unban.
                                            await telegram_client.kick_participant(chat, target_user)
                                            await event.respond("Removed from the group. They may be able to rejoin if the group's settings allow it.")
                                    except Exception as admin_error:
                                        print(f"Natural-language admin action failed: {type(admin_error).__name__}: {str(admin_error)[:180]}")
                                        await event.respond("Telegram rejected that action. Check my permissions and the target member, then try again.")
                                    return

                            if message_text.startswith("/"):
                                return

                            attachment = None
                            try:
                                media = getattr(event.message, "media", None)
                                if media:
                                    file_info = getattr(event, "file", None)
                                    mime_type = getattr(file_info, "mime_type", None) or "application/octet-stream"
                                    file_name = getattr(file_info, "name", None) or "telegram-attachment"
                                    file_size = getattr(file_info, "size", None)
                                    if file_size and file_size > 8 * 1024 * 1024:
                                        attachment = {"error": "Attachment exceeds the 8 MB analysis limit.", "name": file_name, "mime_type": mime_type}
                                    else:
                                        raw_file = await event.download_media(bytes)
                                        if raw_file and len(raw_file) <= 8 * 1024 * 1024:
                                            import base64
                                            attachment = {"name": file_name, "mime_type": mime_type, "size": len(raw_file), "data_base64": base64.b64encode(raw_file).decode("ascii")}
                                        elif raw_file:
                                            attachment = {"error": "Attachment exceeds the 8 MB analysis limit.", "name": file_name, "mime_type": mime_type}
                            except Exception as media_error:
                                print(f"Attachment download failed: {type(media_error).__name__}: {str(media_error)[:160]}")
                                attachment = {"error": "Telegram could not download this attachment."}

                            if not message_text and not attachment:
                                return

                            is_admin = False
                            try:
                                me = await telegram_client.get_me()
                                permissions = await telegram_client.get_permissions(chat, me)
                                is_admin = bool(getattr(permissions, "is_admin", False) or getattr(permissions, "is_creator", False))
                            except Exception:
                                pass

                            request_data = {
                                "sender_id": sender_id,
                                "chat_id": chat_id,
                                "chat_type": chat_type,
                                "chat_title": chat_title,
                                "sender": {"display_name": display_name, "username": username},
                                "group_admin": is_admin,
                                "text": message_text or "Please inspect the attached file or media.",
                                "attachment": attachment,
                            }

                            async with httpx.AsyncClient(timeout=150.0) as client:
                                response = await client.post(
                                    brain_url,
                                    headers={"x-ultron-gateway-secret": gateway_secret},
                                    json=request_data,
                                )
                                response.raise_for_status()
                                payload = response.json()

                            if payload.get("action") == "silent":
                                return
                            reaction = payload.get("reaction")
                            if reaction:
                                try:
                                    await telegram_client.send_reaction(event.chat_id, event.id, reaction)
                                except Exception as reaction_error:
                                    print(f"Telegram reaction failed: {type(reaction_error).__name__}: {str(reaction_error)[:120]}")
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
