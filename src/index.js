const MODEL = "@cf/qwen/qwen3.8-27b";
const TELEGRAM_API = "https://api.telegram.org";

export default {
  async fetch(request, env) {
    const url = new URL(request.url);

    if (request.method === "GET" && url.pathname === "/") {
      return Response.json({ name: "Ultron", status: "online", version: "0.1.0" });
    }

    if (request.method !== "POST" || url.pathname !== "/telegram-webhook") {
      return new Response("Not found", { status: 404 });
    }

    const webhookSecret = request.headers.get("X-Telegram-Bot-Api-Secret-Token");
    if (!env.TELEGRAM_WEBHOOK_SECRET || webhookSecret !== env.TELEGRAM_WEBHOOK_SECRET) {
      return new Response("Unauthorized", { status: 401 });
    }

    let update;
    try {
      update = await request.json();
    } catch {
      return new Response("Invalid JSON", { status: 400 });
    }

    // Telegram retries updates if processing fails. Acknowledge non-message updates.
    const message = update.message;
    if (!message?.chat || !message?.from) return new Response("OK");

    // Private owner-only access. Group chats are deliberately rejected.
    const ownerId = String(env.OWNER_TELEGRAM_ID || "");
    const senderId = String(message.from.id);
    const isPrivate = message.chat.type === "private";
    if (!ownerId || senderId !== ownerId || !isPrivate) {
      if (isPrivate) {
        await sendTelegram(env, message.chat.id, "This assistant is private.");
      }
      return new Response("OK");
    }

    const text = (message.text || message.caption || "").trim();
    if (!text) {
      await sendTelegram(env, message.chat.id, "I can read text right now. Image, document and video support is coming in the next build.");
      return new Response("OK");
    }

    if (text === "/start") {
      await sendTelegram(env, message.chat.id, "ULTRON online.\n\nI'm your private AI assistant. Send me a question to begin.\n\nCommands:\n/help — capabilities\n/reset — clear this chat context (session memory will be added next)");
      return new Response("OK");
    }

    if (text === "/help") {
      await sendTelegram(env, message.chat.id, "ULTRON v0.1\n\nCurrently available: AI text chat powered by Qwen.\nComing next: web search, image/document/video analysis, persistent memory and sandboxed code execution.");
      return new Response("OK");
    }

    if (text === "/reset") {
      await sendTelegram(env, message.chat.id, "There is no saved conversation history yet. Persistent memory is coming next.");
      return new Response("OK");
    }

    await sendTelegram(env, message.chat.id, "Thinking…");

    try {
      const result = await env.AI.run(MODEL, {
        messages: [
          {
            role: "system",
            content: "You are ULTRON, a capable, honest, practical all-purpose AI assistant. Give accurate answers, explain uncertainty, and never claim to have executed tools or accessed files unless you actually have. For code, provide safe, runnable examples."
          },
          { role: "user", content: text }
        ],
        max_tokens: 1200
      });

      const answer = result?.response || result?.choices?.[0]?.message?.content || "I couldn't generate a response. Please try again.";
      await sendTelegramLong(env, message.chat.id, String(answer));
    } catch (error) {
      console.error("Workers AI error:", error);
      await sendTelegram(env, message.chat.id, "I couldn't reach the AI model just now. Please try again shortly.");
    }

    return new Response("OK");
  }
};

async function sendTelegram(env, chatId, text) {
  const response = await fetch(`${TELEGRAM_API}/bot${env.TELEGRAM_BOT_TOKEN}/sendMessage`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ chat_id: chatId, text })
  });
  if (!response.ok) console.error("Telegram sendMessage failed:", await response.text());
}

async function sendTelegramLong(env, chatId, text) {
  const chunks = [];
  for (let i = 0; i < text.length; i += 4000) chunks.push(text.slice(i, i + 4000));
  for (const chunk of chunks) await sendTelegram(env, chatId, chunk);
}
