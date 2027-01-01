import asyncio
import os
import re
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from telethon import TelegramClient, events
import httpx
from telethon.sessions import StringSession
from pytgcalls import PyTgCalls
from conversation import conversation_manager

pending_outbound_messages = {}
pending_outbound_recipients = {}
pending_group_kicks = {}
active_owner_call_files = {}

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
                if owner_id and os.getenv("ULTRON_GATEWAY_SECRET"):
                    conversation_manager.register(
                        voice_calls,
                        owner_id,
                        os.getenv("ULTRON_BRAIN_URL", "https://ultron-telegram-ai.onrender.com/mtproto-message"),
                        os.getenv("ULTRON_GATEWAY_SECRET"),
                    )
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
                            print(f"Telegram incoming message: chat={chat_id} sender={sender_id} type={chat_type} text={message_text[:120]!r}")

                            # Owner-only outbound messaging through ULTRON's dedicated Telegram identity.
                            if event.is_private and sender_id == owner_id and message_text:
                                pending_key = (chat_id, sender_id)
                                pending = pending_outbound_messages.get(pending_key)
                                if pending and time.time() - pending.get("created_at", 0) > 600:
                                    pending_outbound_messages.pop(pending_key, None)
                                    pending = None
                                normalized_private = " ".join(message_text.lower().split())

                                # A bare @username is resolved through Telegram globally where permitted,
                                # not restricted to ULTRON's existing dialogs.
                                bare_username = re.fullmatch(r"@([A-Za-z0-9_]{5,})", message_text.strip())
                                if bare_username:
                                    username = bare_username.group(1)
                                    try:
                                        found = await telegram_client.get_entity("@" + username)
                                        if getattr(found, "bot", False) or getattr(found, "deleted", False):
                                            await event.respond("That username does not resolve to a reachable personal account.")
                                            return
                                        label = " ".join(part for part in (getattr(found, "first_name", "") or "", getattr(found, "last_name", "") or "") if part).strip()
                                        if not label:
                                            label = "@" + username
                                        pending_outbound_recipients[pending_key] = {
                                            "user_id": int(found.id), "label": label, "created_at": time.time()
                                        }
                                        await event.respond("I resolved @" + username + " through Telegram. What would you like me to say?")
                                    except Exception as lookup_error:
                                        print(f"Telegram global username lookup failed: {type(lookup_error).__name__}: {str(lookup_error)[:160]}")
                                        await event.respond("Telegram couldn't resolve @" + username + ". Check the exact public username; some accounts cannot be found because of privacy or availability.")
                                    return

                                selected = pending_outbound_recipients.get(pending_key)
                                if selected and time.time() - selected.get("created_at", 0) > 600:
                                    pending_outbound_recipients.pop(pending_key, None)
                                    selected = None
                                if selected and normalized_private not in ("cancel", "cancel send", "cancel message"):
                                    body_text = re.sub(r"^(?:say|tell him|tell her|send him|send her|message him|message her)\s*[:,]?\s*", "", message_text, flags=re.IGNORECASE).strip()
                                    if body_text:
                                        pending_outbound_messages[pending_key] = {
                                            "user_id": selected["user_id"], "message": body_text[:4000],
                                            "label": selected["label"], "created_at": time.time()
                                        }
                                        pending_outbound_recipients.pop(pending_key, None)
                                        await event.respond("Message for " + selected["label"] + ":\n\n" + body_text[:3500] + "\n\nReply CONFIRM SEND to deliver it, or CANCEL to discard.")
                                        return
                                call_match = re.match(
                                    r"^\s*(?:/callme|/call|call me(?: now)?|please call me(?: now)?|can you call me(?: now)?|start(?: a)? call)\b(?:\s*[:,-]?\s*(.*))?$",
                                    message_text,
                                    re.IGNORECASE,
                                )
                                if call_match:
                                    call_text = (call_match.group(1) or "").strip()[:900]
                                    await event.respond("Got it. Starting your Telegram call now...")
                                    call_url = os.getenv("ULTRON_BRAIN_CALL_URL", "https://ultron-telegram-ai.onrender.com/owner-voice-call")
                                    try:
                                        async with httpx.AsyncClient(timeout=190.0) as call_client:
                                            call_response = await call_client.post(
                                                call_url,
                                                headers={"x-ultron-gateway-secret": gateway_secret},
                                                json={"chat_id": owner_id, "text": call_text},
                                            )
                                            call_payload = call_response.json()
                                            if not call_response.is_success or not call_payload.get("ok"):
                                                raise RuntimeError(call_payload.get("error") or "Voice call request was rejected")
                                        await event.respond("Your Telegram call is ringing. Answer it now.")
                                    except Exception as call_error:
                                        error_text = str(call_error)
                                        print(f"Owner Telegram call command failed: {type(call_error).__name__}: {error_text[:180]}")
                                        if "monthly free character allowance exhausted" in error_text.lower():
                                            await event.respond("I can't start a spoken call right now because the SONIVOX monthly free voice allowance has been used up. It resets at the start of next month. Text chat is still available.")
                                        else:
                                            await event.respond("I couldn't start the call. The voice request failed; try again shortly.")
                                    return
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
                                # These commands read only the Telegram dialogs belonging to this MTProto session.
                                list_command = re.fullmatch(r"(?:/chats|/chatlist|show my chats|show your chats|list your chats|view your chats)(?:\s+(\d+))?", normalized_private)
                                search_command = re.fullmatch(r"(?:/searchchat|search my chats|find in your chats)\s+(.+)", message_text, re.IGNORECASE)
                                if list_command or search_command or re.search(r"\b(?:show|list|view|check)\s+(?:(?:me|my)\s+)?(?:your\s+own\s+|your\s+|own\s+)?(?:chats|conversations|chat\s+list)\b|\bwho(?:'s| is)\s+on\s+your\s+chat\s+list\b", normalized_private):
                                    try:
                                        own_dialogs = await telegram_client.get_dialogs(limit=200)
                                        rows = []
                                        for dialog in own_dialogs:
                                            entity = dialog.entity
                                            if getattr(entity, "bot", False) or getattr(entity, "deleted", False):
                                                continue
                                            title = (dialog.name or getattr(entity, "username", None) or str(dialog.id)).strip()
                                            username = getattr(entity, "username", None)
                                            rows.append((title, username, dialog.id))
                                        if search_command:
                                            query = " ".join(search_command.group(1).casefold().lstrip("@").split())
                                            rows = [row for row in rows if query in row[0].casefold() or query in (row[1] or "").casefold()]
                                            page = 1
                                        else:
                                            page = int(list_command.group(1) or 1) if list_command else 1
                                        page = max(1, min(page, max(1, (len(rows) + 29) // 30)))
                                        start = (page - 1) * 30
                                        selected_rows = rows[start:start + 30]
                                        if search_command:
                                            heading = "Matches in my own Telegram chats"
                                        else:
                                            heading = f"My Telegram chats — page {page}/{max(1, (len(rows) + 29) // 30)}"
                                        lines = [heading]
                                        for title, username, dialog_id in selected_rows:
                                            lines.append("• " + title + (("  @" + username) if username else ""))
                                        if not selected_rows:
                                            lines.append("No matching conversations found in my own Telegram chat list." if search_command else "My Telegram account has no visible conversations.")
                                        elif not search_command and len(rows) > 30:
                                            lines.append("Use /chats " + str(page + 1) + " for the next page." if page * 30 < len(rows) else "You are viewing the last page.")
                                        await event.respond("\n".join(lines))
                                    except Exception as dialog_error:
                                        print(f"Telegram dialog listing/search failed: {type(dialog_error).__name__}: {str(dialog_error)[:160]}")
                                        await event.respond("I couldn't load my Telegram chat list just now.")
                                    return

                                match = re.search(
                                    r"(?:message|text|tell|send\s+(?:a\s+)?message\s+to)\s+(.+?)\s+(?:and\s+say|saying|say|:)\s+(.+)$",
                                    message_text, re.IGNORECASE
                                )
                                if match:
                                    recipient_ref = match.group(1).strip()
                                    body = match.group(2).strip()
                                    if not body:
                                        await event.respond("Include the exact message you want sent.")
                                        return
                                    try:
                                        recipient = None
                                        # Resolve @username, phone, or numeric Telegram ID directly.
                                        if recipient_ref.startswith("@"):
                                            recipient = await telegram_client.get_entity(recipient_ref)
                                        elif recipient_ref.startswith("+"):
                                            phone = re.sub(r"[^+\d]", "", recipient_ref)
                                            if len(re.sub(r"\D", "", phone)) < 10:
                                                await event.respond("Use a valid international phone number.")
                                                return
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
                                        elif recipient_ref.isdigit():
                                            recipient = await telegram_client.get_entity(int(recipient_ref))
                                        else:
                                            # Name lookup is deliberately scoped to ULTRON's own dialogs.
                                            wanted = " ".join(recipient_ref.casefold().split())
                                            dialogs = await telegram_client.get_dialogs(limit=200)
                                            matches = []
                                            for dialog in dialogs:
                                                entity = dialog.entity
                                                if getattr(entity, "bot", False) or getattr(entity, "deleted", False):
                                                    continue
                                                name = " ".join((dialog.name or "").casefold().split())
                                                username = (getattr(entity, "username", None) or "").casefold()
                                                if name == wanted or username == wanted.lstrip("@"):
                                                    matches.append(entity)
                                            if len(matches) > 1:
                                                options = []
                                                for entity in matches[:8]:
                                                    label = " ".join(part for part in (getattr(entity, "first_name", "") or "", getattr(entity, "last_name", "") or "") if part).strip()
                                                    if not label:
                                                        label = getattr(entity, "title", None) or getattr(entity, "username", None) or str(entity.id)
                                                    options.append(f"• {label} (ID: {entity.id})")
                                                await event.respond("I found more than one matching chat. Tell me which one:\n" + "\n".join(options))
                                                return
                                            if matches:
                                                recipient = matches[0]
                                        if not recipient:
                                            await event.respond("I couldn't find that person in my Telegram chats. Ask me to show my chats, or give me their exact @username.")
                                            return
                                        if getattr(recipient, "bot", False) or getattr(recipient, "deleted", False):
                                            await event.respond("That account is not a reachable personal Telegram account.")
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
                                            "I found " + label + " in my Telegram account.\n\nMessage to send:\n" + body[:3500]
                                            + "\n\nReply CONFIRM SEND to deliver it, or CANCEL to discard."
                                        )
                                    except Exception as lookup_error:
                                        print(f"Telegram dialog recipient lookup failed: {type(lookup_error).__name__}: {str(lookup_error)[:180]}")
                                        await event.respond("I couldn't resolve that recipient from my Telegram account: " + str(lookup_error)[:120])
                                    return

                            # Natural-language group administration. The requester and
                            # ULTRON's Telegram account are checked against live Telegram
                            # permissions; message text alone never grants authority.
                            if event.is_group and message_text:
                                normalized = " ".join(message_text.lower().split())
                                action = None
                                invite_match = re.search(
                                    r"\b(?:invite|add)(?:\s+(?:him|her|them|this person|that person|this user|that user))?(?:\s+to\s+(?:the\s+)?group)?\s+(@[A-Za-z0-9_]{5,})\b",
                                    message_text,
                                    re.IGNORECASE,
                                )
                                invite_username = invite_match.group(1) if invite_match else None
                                confirm_kick_match = re.fullmatch(
                                    r"\s*confirm(?:\s*:\s*|\s+)(?:kick|remove)\s+(@[A-Za-z0-9_]{5,})\s*",
                                    message_text,
                                    re.IGNORECASE,
                                )
                                remove_match = re.search(
                                    r"\b(?:remove|kick)\s+(@[A-Za-z0-9_]{5,})\b",
                                    message_text,
                                    re.IGNORECASE,
                                )
                                remove_username = None
                                pending_kick_key = (chat_id, sender_id)
                                pending_kick = pending_group_kicks.get(pending_kick_key)
                                pending_is_valid = bool(
                                    pending_kick
                                    and time.time() - pending_kick.get("created_at", 0) <= 300
                                )
                                affirmative = bool(re.fullmatch(
                                    r"(?:yes|yeah|yep|yup|sure|do it|just do|just do it|go ahead|go on|please do|do am|abeg do am|make it happen|handle it|proceed|kick him|kick her|confirm)(?: bro| man| please| abeg)?[.! ]*",
                                    normalized,
                                    re.IGNORECASE,
                                ))
                                negative = bool(re.fullmatch(
                                    r"(?:no|nope|nah|cancel|leave it|don't|do not)(?: bro| man| please)?[.! ]*",
                                    normalized,
                                    re.IGNORECASE,
                                ))
                                if pending_is_valid and affirmative:
                                    remove_username = pending_kick["username"]
                                    pending_group_kicks.pop(pending_kick_key, None)
                                elif pending_is_valid and negative:
                                    pending_group_kicks.pop(pending_kick_key, None)
                                    await event.respond("Alright, leaving them.")
                                    return
                                elif confirm_kick_match:
                                    confirmed_username = confirm_kick_match.group(1)
                                    pending_kick = pending_group_kicks.get(pending_kick_key)
                                    if (pending_kick
                                            and time.time() - pending_kick.get("created_at", 0) <= 300
                                            and pending_kick.get("username", "").casefold() == confirmed_username.casefold()):
                                        remove_username = confirmed_username
                                        pending_group_kicks.pop(pending_kick_key, None)
                                    else:
                                        pending_group_kicks.pop(pending_kick_key, None)
                                        await event.respond("No pending kick for that username. Ask me to kick them first.")
                                        return
                                elif remove_match:
                                    remove_username = remove_match.group(1)
                                    pending_group_kicks[pending_kick_key] = {
                                        "username": remove_username,
                                        "created_at": time.time(),
                                    }
                                    await event.respond(
                                        "Want me to kick " + remove_username + "? Just say yes."
                                    )
                                    return

                                # Answer natural-language admin-status questions from Telegram itself,
                                # not from the language model's guess.
                                asks_admin_status = bool(re.search(
                                    r"\b(?:are you|you're|you are|am i|i am|so am i).{0,45}\b(?:an?\s+)?admin(?:istrator)?\b|\b(?:admin|administrator)\s+(?:status|rights|permissions)\b",
                                    normalized,
                                    re.IGNORECASE,
                                ))
                                if asks_admin_status:
                                    actor = await event.get_sender()
                                    me = await telegram_client.get_me()
                                    actor_permissions = await telegram_client.get_permissions(chat, actor)
                                    me_permissions = await telegram_client.get_permissions(chat, me)
                                    actor_admin = bool(getattr(actor_permissions, "is_admin", False) or getattr(actor_permissions, "is_creator", False))
                                    me_admin = bool(getattr(me_permissions, "is_admin", False) or getattr(me_permissions, "is_creator", False))
                                    actor_rights = getattr(actor_permissions, "admin_rights", None)
                                    me_rights = getattr(me_permissions, "admin_rights", None)
                                    actor_invite = bool(getattr(actor_rights, "invite_users", False) or getattr(actor_permissions, "is_creator", False))
                                    me_invite = bool(getattr(me_rights, "invite_users", False) or getattr(me_permissions, "is_creator", False))
                                    actor_ban = bool(getattr(actor_rights, "ban_users", False) or getattr(actor_permissions, "is_creator", False))
                                    me_ban = bool(getattr(me_rights, "ban_users", False) or getattr(me_permissions, "is_creator", False))
                                    await event.respond(
                                        ("Yes, I have Telegram admin status." if me_admin else "No, I do not currently have Telegram admin status.")
                                        + (" I can invite members." if me_invite else " I do not currently have invite-member permission.")
                                        + (" I can remove members." if me_ban else " I do not currently have ban/remove-member permission.")
                                        + (" You also have admin status." if actor_admin else " You do not currently have admin status.")
                                        + (" You have invite-member permission." if actor_invite else " You do not currently have invite-member permission.")
                                        + (" You have ban/remove-member permission." if actor_ban else " You do not currently have ban/remove-member permission.")
                                    )
                                    return

                                if invite_username:
                                    action = "invite"
                                elif remove_username:
                                    action = "remove"
                                elif any(term in normalized for term in (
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
                                    elif command.startswith("invite ") or command.startswith("add "):
                                        invite_username = command.split(maxsplit=1)[1].strip()
                                        if not re.fullmatch(r"@?[A-Za-z0-9_]{5,}", invite_username):
                                            await event.respond("Give me a valid Telegram username, such as /ultron invite @username.")
                                            return
                                        if not invite_username.startswith("@"):
                                            invite_username = "@" + invite_username
                                        action = "invite"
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
                                            + "\nYou can ask me to invite @username, or reply to a member and ask me to remove them. Reply to a message to delete or pin it."
                                        )
                                        return
                                    else:
                                        await event.respond("That admin action is not supported yet.")
                                        return

                                if action:
                                    print(f"Telegram admin action detected: action={action} chat={chat_id} sender={sender_id} target={remove_username or invite_username or 'reply-target'}")
                                    try:
                                        actor = await event.get_sender()
                                        actor_permissions = await telegram_client.get_permissions(chat, actor)
                                        me = await telegram_client.get_me()
                                        me_permissions = await telegram_client.get_permissions(chat, me)
                                        print(f"Telegram permission diagnostic: me_id={getattr(me, 'id', None)} is_admin={getattr(me_permissions, 'is_admin', None)} is_creator={getattr(me_permissions, 'is_creator', None)} admin_rights={getattr(me_permissions, 'admin_rights', None)!r}")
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
                                            "invite": "invite_users",
                                        }[action]
                                        def can_perform_admin_action(permissions, is_creator, is_admin):
                                            if is_creator:
                                                return True
                                            rights = getattr(permissions, "admin_rights", None)
                                            if action == "invite" and rights is None and is_admin:
                                                return True
                                            return has_rights(permissions, required_right, is_creator)
                                        if not can_perform_admin_action(actor_permissions, actor_is_creator, actor_is_admin):
                                            await event.respond("Your Telegram admin role does not include permission to " + action + " members/messages.")
                                            return
                                        if not can_perform_admin_action(me_permissions, me_is_creator, me_is_admin):
                                            await event.respond("I have admin status, but Telegram has not granted me the specific permission to " + action + ".")
                                            return

                                        if action == "invite":
                                            try:
                                                target_user = None
                                                lookup_error = None
                                                try:
                                                    target_user = await telegram_client.get_entity(invite_username)
                                                except Exception as direct_lookup_error:
                                                    lookup_error = direct_lookup_error

                                                # Username resolution can fail for users already known to
                                                # this account. Search the authenticated account's saved
                                                # Telegram contacts before giving up.
                                                if target_user is None:
                                                    try:
                                                        from telethon.tl.functions.contacts import GetContactsRequest
                                                        contact_result = await telegram_client(GetContactsRequest(hash=0))
                                                        wanted = invite_username.lstrip("@").casefold()
                                                        for contact in getattr(contact_result, "users", []) or []:
                                                            contact_username = (getattr(contact, "username", None) or "").casefold()
                                                            if contact_username == wanted:
                                                                target_user = contact
                                                                print("Invite target resolved from ULTRON's saved Telegram contacts.")
                                                                break
                                                    except Exception as contacts_error:
                                                        print(f"Saved Telegram contact lookup failed: {type(contacts_error).__name__}: {str(contacts_error)[:160]}")

                                                if target_user is None:
                                                    raise lookup_error or ValueError("No matching Telegram user was found in username lookup or saved contacts.")

                                                if getattr(target_user, "bot", False) or getattr(target_user, "deleted", False):
                                                    await event.respond("That username does not resolve to a reachable personal Telegram account.")
                                                    return
                                                try:
                                                    await telegram_client.get_permissions(chat, target_user)
                                                    await event.respond("@" + (getattr(target_user, "username", None) or invite_username.lstrip("@")) + " is already in this group.")
                                                    return
                                                except Exception:
                                                    pass
                                                from telethon.tl.types import Channel, Chat
                                                if isinstance(chat, Channel):
                                                    await telegram_client.invite_to_channel(chat, target_user)
                                                elif isinstance(chat, Chat):
                                                    from telethon.tl.functions.messages import AddChatUserRequest
                                                    await telegram_client(AddChatUserRequest(
                                                        chat_id=chat.id, user_id=target_user, fwd_limit=0
                                                    ))
                                                else:
                                                    await event.respond("I couldn't determine this group's Telegram type, so I did not send an invite.")
                                                    return
                                                await event.respond("Invited @" + (getattr(target_user, "username", None) or invite_username.lstrip("@")) + " to the group.")
                                            except Exception as invite_error:
                                                error_type = type(invite_error).__name__
                                                error_detail = " ".join(str(invite_error).split())[:180]
                                                print(f"Telegram group invite failed: {error_type}: {error_detail}")
                                                await event.respond("Telegram invite failed (" + error_type + "). " + (error_detail or "Telegram returned no additional details.") + " Check the exact username and my invite permission.")
                                            return

                                        target_message = None
                                        if action == "remove" and remove_username:
                                            try:
                                                target_user = await telegram_client.get_entity(remove_username)
                                            except Exception as target_lookup_error:
                                                print(f"Removal target lookup failed: {type(target_lookup_error).__name__}: {str(target_lookup_error)[:160]}")
                                                await event.respond("I couldn't find " + remove_username + " on Telegram. Check the exact username.")
                                                return
                                        else:
                                            if not event.is_reply:
                                                await event.respond("Reply to the member or message you mean, or use: Remove @username.")
                                                return
                                            target_message = await event.get_reply_message()
                                        if action == "delete":
                                            await telegram_client.delete_messages(chat, [target_message.id])
                                            await event.respond("Message deleted.")
                                        elif action == "pin":
                                            await telegram_client.pin_message(chat, target_message, notify=False)
                                            await event.respond("Pinned.")
                                        elif action == "remove":
                                            if target_message is not None:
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
                            media = getattr(event.message, "media", None)
                            # Telegram shared contact cards are structured MessageMediaContact
                            # objects, not downloadable files. Extract their fields directly.
                            if media and media.__class__.__name__ == "MessageMediaContact":
                                contact_first = str(getattr(media, "first_name", "") or "").strip()
                                contact_last = str(getattr(media, "last_name", "") or "").strip()
                                contact_phone = str(getattr(media, "phone_number", "") or "").strip()
                                contact_vcard = str(getattr(media, "vcard", "") or "").strip()
                                contact_name = " ".join(part for part in (contact_first, contact_last) if part)
                                contact_details = ["SHARED TELEGRAM CONTACT CARD"]
                                if contact_name:
                                    contact_details.append("Name: " + contact_name)
                                if contact_phone:
                                    contact_details.append("Phone: " + contact_phone)
                                if contact_vcard:
                                    contact_details.append("Additional contact card data: " + contact_vcard[:1500])
                                message_text = (message_text + "\\n\\n" + "\\n".join(contact_details)).strip()
                                print("Telegram contact card extracted:", contact_name[:80], bool(contact_phone))
                            try:
                                media = getattr(event.message, "media", None)
                                if media:
                                    file_info = getattr(event, "file", None)
                                    mime_type = getattr(file_info, "mime_type", None) or "application/octet-stream"
                                    file_name = getattr(file_info, "name", None) or "telegram-attachment"
                                    document = getattr(event.message, "document", None)
                                    attributes = getattr(document, "attributes", []) or []
                                    is_voice_note = bool(getattr(event.message, "voice", False)) or any(
                                        attr.__class__.__name__ == "DocumentAttributeAudio"
                                        and bool(getattr(attr, "voice", False))
                                        for attr in attributes
                                    )
                                    if is_voice_note:
                                        mime_type = "audio/ogg"
                                        if not file_name or file_name == "telegram-attachment" or "." not in file_name:
                                            file_name = "telegram-voice.ogg"
                                    elif mime_type.startswith("audio/") and "." not in file_name:
                                        audio_extension = {
                                            "audio/ogg": "ogg", "audio/opus": "opus",
                                            "audio/mpeg": "mp3", "audio/mp4": "m4a",
                                            "audio/wav": "wav", "audio/flac": "flac",
                                            "audio/aac": "aac", "audio/webm": "webm",
                                        }.get(mime_type, "ogg")
                                        file_name = "telegram-audio." + audio_extension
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

                            request_data["stream"] = False
                            payload = None
                            async with httpx.AsyncClient(timeout=150.0) as client:
                                response = await client.post(
                                    brain_url,
                                    headers={"x-ultron-gateway-secret": gateway_secret},
                                    json=request_data,
                                )
                                response.raise_for_status()
                                payload = response.json()
                            if not payload:
                                raise RuntimeError("Brain stream ended without a result event.")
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
                            voice_segments = payload.get("voice_audio_base64") or []
                            if isinstance(voice_segments, list):
                                for segment_index, encoded_audio in enumerate(voice_segments[:4]):
                                    try:
                                        import base64
                                        import subprocess
                                        import imageio_ffmpeg
                                        raw_audio = base64.b64decode(str(encoded_audio), validate=True)
                                        ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
                                        converted = subprocess.run(
                                            [ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "wav", "-i", "pipe:0", "-vn", "-c:a", "libopus", "-b:a", "32k", "-vbr", "on", "-application", "voip", "-f", "ogg", "pipe:1"],
                                            input=raw_audio, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=45, check=True
                                        )
                                        await telegram_client.send_file(
                                            event.chat_id,
                                            file=("ultron-voice.ogg", converted.stdout),
                                            voice_note=True,
                                            force_document=False,
                                        )
                                        print(f"Optional SONIVOX voice note {segment_index + 1} delivered through ULTRON's own Telegram account.")
                                    except Exception as voice_error:
                                        print(f"Optional voice-note delivery failed: {type(voice_error).__name__}: {str(voice_error)[:180]}")

                            image_results = payload.get("image_results") or []
                            if isinstance(image_results, list):
                                async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as image_client:
                                    for image_index, item in enumerate(image_results[:4]):
                                        try:
                                            if not isinstance(item, dict):
                                                continue
                                            image_url = str(item.get("imageUrl") or "")
                                            if not image_url.startswith("https://"):
                                                continue
                                            image_response = await image_client.get(image_url)
                                            image_response.raise_for_status()
                                            content_type = image_response.headers.get("content-type", "").split(";")[0].lower()
                                            image_bytes = image_response.content
                                            if not content_type.startswith("image/") or len(image_bytes) < 1024 or len(image_bytes) > 8 * 1024 * 1024:
                                                continue
                                            extension = "png" if "png" in content_type else "webp" if "webp" in content_type else "gif" if "gif" in content_type else "jpg"
                                            caption_parts = [
                                                str(item.get("title") or "ULTRON image result"),
                                                "Creator: " + str(item.get("creator") or "Unknown") if item.get("creator") else "",
                                                "Licence: " + str(item.get("license") or "") if item.get("license") else "",
                                                str(item.get("attribution") or ""),
                                                "Source: " + str(item.get("url") or "") if item.get("url") else "",
                                            ]
                                            caption = "\\n".join(part for part in caption_parts if part)[:950]
                                            await telegram_client.send_file(
                                                event.chat_id,
                                                file=(f"ultron-research-image-{image_index + 1}.{extension}", image_bytes),
                                                caption=caption,
                                                force_document=False,
                                            )
                                            print("Research image delivered through ULTRON's own Telegram account.")
                                        except Exception as image_error:
                                            print(f"Research image delivery failed: {type(image_error).__name__}: {str(image_error)[:160]}")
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

    watchdog_task = None
    if telegram_client and await telegram_client.is_user_authorized():
        async def maintain_telegram_connection():
            while True:
                await asyncio.sleep(30)
                try:
                    if not telegram_client.is_connected():
                        print("Telegram connection lost; reconnecting...")
                        await telegram_client.connect()
                    if not await telegram_client.is_user_authorized():
                        state.update(
                            telegram_session="unauthorized",
                            messaging="error",
                            detail="Telegram session is no longer authorized. A fresh session string is required.",
                        )
                        continue
                    if state.get("telegram_session") != "connected":
                        state.update(
                            telegram_session="connected",
                            messaging="listening" if gateway_secret else "not_configured",
                            detail="Telegram MTProto connection recovered; incoming message handler remains registered.",
                        )
                        print("Telegram MTProto connection recovered.")
                except asyncio.CancelledError:
                    raise
                except Exception as reconnect_error:
                    state.update(
                        telegram_session="reconnecting",
                        messaging="reconnecting",
                        detail=f"Telegram reconnect attempt failed: {type(reconnect_error).__name__}: {str(reconnect_error)[:180]}",
                    )
                    print(f"Telegram reconnect failed: {type(reconnect_error).__name__}: {str(reconnect_error)[:180]}")

        watchdog_task = asyncio.create_task(maintain_telegram_connection())

    yield

    if watchdog_task:
        watchdog_task.cancel()
        try:
            await watchdog_task
        except asyncio.CancelledError:
            pass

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
        "purpose": "Dedicated MTProto transport for Telegram messaging and private calls",
        "setup": state,
    }


@app.get("/health")
async def health():
    connected = bool(telegram_client and telegram_client.is_connected())
    authorized = bool(connected and await telegram_client.is_user_authorized())
    engine = conversation_manager.engine
    return {
        "ok": True,
        "service": "ultron-voice-gateway",
        "telegram_connected": connected,
        "telegram_authorized": authorized,
        "voice_transport_started": voice_calls is not None,
        "call_active": bool(engine and engine.active),
        "call_state": engine.state if engine else "idle",
    }


@app.get("/conversation-status")
async def conversation_status(request: Request):
    secret = os.getenv("ULTRON_GATEWAY_SECRET", "")
    supplied = request.headers.get("x-ultron-gateway-secret", "")
    if not secret or not supplied or not __import__("hmac").compare_digest(secret, supplied):
        raise HTTPException(status_code=401, detail="Unauthorized")
    engine = conversation_manager.engine
    return {
        "ok": True,
        "active": bool(engine and engine.active),
        "state": engine.state if engine else "idle",
        "stale": bool(engine and engine.is_stale()),
        "started_at": engine.started_at if engine else None,
        "last_incoming_frame_at": engine.last_frame_at if engine else None,
        "turn_count": engine.turn_count if engine else 0,
        "stop_reason": engine.stop_reason if engine else None,
    }

@app.post("/send-voice")
async def send_voice(request: Request):
    secret = os.getenv("ULTRON_GATEWAY_SECRET", "")
    supplied = request.headers.get("x-ultron-gateway-secret", "")
    if not secret or not supplied or not __import__("hmac").compare_digest(secret, supplied):
        raise HTTPException(status_code=401, detail="Unauthorized")

    owner_id = str(os.getenv("OWNER_TELEGRAM_ID", ""))
    if not owner_id:
        raise HTTPException(status_code=503, detail="Owner Telegram ID is not configured")

    content_length = int(request.headers.get("content-length", "0") or "0")
    if content_length > 36 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Voice payload exceeds the 36 MB limit")

    payload = await request.json()
    chat_id = str(payload.get("chat_id", ""))
    if chat_id != owner_id:
        raise HTTPException(status_code=403, detail="Voice delivery is restricted to the owner chat")

    segments = payload.get("audio_segments_base64")
    if not isinstance(segments, list) or not segments or len(segments) > 4:
        raise HTTPException(status_code=400, detail="Expected between one and four WAV audio segments")
    if telegram_client is None or not telegram_client.is_connected() or not await telegram_client.is_user_authorized():
        raise HTTPException(status_code=503, detail="ULTRON Telegram account is not connected")

    import base64
    import subprocess
    import imageio_ffmpeg

    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    sent = 0
    for index, encoded in enumerate(segments):
        if not isinstance(encoded, str) or len(encoded) > 9 * 1024 * 1024:
            raise HTTPException(status_code=413, detail="Audio segment is too large")
        try:
            raw_audio = base64.b64decode(encoded, validate=True)
            if not raw_audio.startswith(b"RIFF") or len(raw_audio) > 6 * 1024 * 1024:
                raise ValueError("Expected a WAV segment within the 6 MB limit")
            converted = await asyncio.to_thread(
                subprocess.run,
                [ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "wav", "-i", "pipe:0", "-vn", "-c:a", "libopus", "-b:a", "32k", "-vbr", "on", "-application", "voip", "-f", "ogg", "pipe:1"],
                input=raw_audio,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=45,
                check=True,
            )
            if not converted.stdout:
                raise RuntimeError("FFmpeg returned empty OGG audio")
            await telegram_client.send_file(
                int(chat_id),
                file=("ultron-voice.ogg", converted.stdout),
                voice_note=True,
                force_document=False,
            )
            sent += 1
        except HTTPException:
            raise
        except Exception as error:
            print(f"SONIVOX voice delivery failed for segment {index + 1}: {type(error).__name__}: {str(error)[:160]}")
            raise HTTPException(status_code=502, detail=f"Could not convert or deliver voice segment {index + 1}") from error

    return {"ok": True, "sent": sent}


@app.get("/health")
async def health():
    return {"ok": True, "service": "ultron-voice-gateway"}


@app.get("/status")
async def status():
    return state

from mobile_api import router as mobile_router
app.include_router(mobile_router)


@app.post("/call-owner")
async def call_owner(request: Request):
    secret = os.getenv("ULTRON_GATEWAY_SECRET", "")
    supplied = request.headers.get("x-ultron-gateway-secret", "")
    if not secret or not supplied or not __import__("hmac").compare_digest(secret, supplied):
        raise HTTPException(status_code=401, detail="Unauthorized")

    owner_id = str(os.getenv("OWNER_TELEGRAM_ID", ""))
    if not owner_id:
        raise HTTPException(status_code=503, detail="Owner Telegram ID is not configured")
    payload = await request.json()
    if str(payload.get("chat_id", "")) != owner_id:
        raise HTTPException(status_code=403, detail="Calls are restricted to the owner")
    if voice_calls is None or telegram_client is None or not telegram_client.is_connected() or not await telegram_client.is_user_authorized():
        raise HTTPException(status_code=503, detail="Private-call transport is not connected")
    if owner_id in active_owner_call_files:
        raise HTTPException(status_code=409, detail="An owner call is already active")

    segments = payload.get("audio_segments_base64")
    if not isinstance(segments, list) or not segments or len(segments) > 4:
        raise HTTPException(status_code=400, detail="Expected one to four WAV audio segments")

    import base64
    import tempfile
    import wave

    temp = tempfile.NamedTemporaryFile(prefix="ultron-call-", suffix=".wav", delete=False)
    path = temp.name
    temp.close()
    total_duration = 0.0
    try:
        params = None
        frames = []
        for index, encoded in enumerate(segments):
            if not isinstance(encoded, str) or len(encoded) > 9 * 1024 * 1024:
                raise HTTPException(status_code=413, detail="Audio segment is too large")
            raw = base64.b64decode(encoded, validate=True)
            if len(raw) > 6 * 1024 * 1024 or not raw.startswith(b"RIFF"):
                raise HTTPException(status_code=400, detail="Each segment must be a WAV file within 6 MB")
            source = tempfile.NamedTemporaryFile(prefix="ultron-call-segment-", suffix=".wav", delete=False)
            source_path = source.name
            source.write(raw)
            source.close()
            try:
                with wave.open(source_path, "rb") as wav:
                    current = wav.getparams()
                    if params is None:
                        params = current
                    elif (current.nchannels, current.sampwidth, current.framerate, current.comptype) != (params.nchannels, params.sampwidth, params.framerate, params.comptype):
                        raise HTTPException(status_code=400, detail="SONIVOX WAV segments must use matching audio formats")
                    frames.append(wav.readframes(wav.getnframes()))
                    total_duration += wav.getnframes() / float(wav.getframerate())
            finally:
                try:
                    os.unlink(source_path)
                except OSError:
                    pass
        if not params or not frames or total_duration <= 0 or total_duration > 120:
            raise HTTPException(status_code=400, detail="Call audio must be between 0 and 120 seconds")
        with wave.open(path, "wb") as output:
            output.setparams(params)
            for chunk in frames:
                output.writeframes(chunk)

        await voice_calls.play(int(owner_id), path)
        active_owner_call_files[owner_id] = path

        async def finish_call_after_playback():
            await asyncio.sleep(total_duration + 15)
            try:
                await voice_calls.leave_call(int(owner_id))
            except Exception as error:
                print(f"Owner private-call hangup: {type(error).__name__}: {str(error)[:140]}")
            finally:
                active_owner_call_files.pop(owner_id, None)
                try:
                    os.unlink(path)
                except OSError:
                    pass

        asyncio.create_task(finish_call_after_playback())
        return {"ok": True, "status": "connected", "audio_duration_seconds": round(total_duration, 1)}
    except HTTPException:
        try:
            os.unlink(path)
        except OSError:
            pass
        raise
    except Exception as error:
        try:
            os.unlink(path)
        except OSError:
            pass
        print(f"Owner private-call start failed: {type(error).__name__}: {str(error)[:180]}")
        raise HTTPException(status_code=502, detail="Could not establish the Telegram private call") from error


@app.post("/conversation-owner")
async def start_conversation_owner(request: Request):
    secret = os.getenv("ULTRON_GATEWAY_SECRET", "")
    supplied = request.headers.get("x-ultron-gateway-secret", "")
    if not secret or not supplied or not __import__("hmac").compare_digest(secret, supplied):
        raise HTTPException(status_code=401, detail="Unauthorized")

    owner_id = str(os.getenv("OWNER_TELEGRAM_ID", ""))
    if not owner_id:
        raise HTTPException(status_code=503, detail="Owner Telegram ID is not configured")
    payload = await request.json()
    if str(payload.get("chat_id", "")) != owner_id:
        raise HTTPException(status_code=403, detail="Calls are restricted to the owner")
    segments = payload.get("audio_segments_base64")
    if not isinstance(segments, list) or not segments or len(segments) > 4:
        raise HTTPException(status_code=400, detail="Expected one to four opening WAV segments")
    if voice_calls is None or telegram_client is None or not telegram_client.is_connected() or not await telegram_client.is_user_authorized():
        raise HTTPException(status_code=503, detail="Private-call transport is not connected")
    try:
        result = await conversation_manager.start(owner_id, segments)
        return result
    except PermissionError as error:
        raise HTTPException(status_code=403, detail=str(error)) from error
    except RuntimeError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except Exception as error:
        print("Owner conversational call start failed:", type(error).__name__, str(error)[:180])
        raise HTTPException(status_code=502, detail="Could not establish the conversational Telegram call") from error


@app.post("/hangup-owner")
async def hangup_owner(request: Request):
    secret = os.getenv("ULTRON_GATEWAY_SECRET", "")
    supplied = request.headers.get("x-ultron-gateway-secret", "")
    if not secret or not supplied or not __import__("hmac").compare_digest(secret, supplied):
        raise HTTPException(status_code=401, detail="Unauthorized")
    owner_id = str(os.getenv("OWNER_TELEGRAM_ID", ""))
    if not owner_id or str((await request.json()).get("chat_id", "")) != owner_id:
        raise HTTPException(status_code=403, detail="Owner only")
    if voice_calls is None:
        raise HTTPException(status_code=503, detail="Private-call transport is not connected")
    if conversation_manager.engine and conversation_manager.engine.active:
        await conversation_manager.stop(owner_id)
        return {"ok": True, "status": "ended"}
    try:
        await voice_calls.leave_call(int(owner_id))
    except Exception as error:
        raise HTTPException(status_code=409, detail="No active owner call") from error
    path = active_owner_call_files.pop(owner_id, None)
    if path:
        try:
            os.unlink(path)
        except OSError:
            pass
    return {"ok": True, "status": "ended"}
