import http from "node:http";

const PORT = Number(process.env.PORT || 3000);
const TELEGRAM_API = "https://api.telegram.org";
const OPENROUTER_API = "https://openrouter.ai/api/v1/chat/completions";
const MODEL = process.env.OPENROUTER_MODEL || "openrouter/free";
const MAX_BODY_BYTES = 1024 * 1024;
const conversations = new Map();

const server = http.createServer(async (req, res) => {
  const url = new URL(req.url || "/", `http://${req.headers.host || "localhost"}`);

  if (req.method === "GET" && url.pathname === "/") {
    return json(res, 200, {
      name: "ULTRON",
      status: "online",
      version: "0.2.0",
      platform: "Render",
      aiConfigured: Boolean(process.env.OPENROUTER_API_KEY),
      telegramConfigured: Boolean(process.env.TELEGRAM_BOT_TOKEN && process.env.OWNER_TELEGRAM_ID)
    });
  }

  if (req.method !== "POST" || url.pathname !== "/telegram-webhook") {
    return json(res, 404, { error: "Not found" });
  }

  if (!process.env.TELEGRAM_WEBHOOK_SECRET ||
      req.headers["x-telegram-bot-api-secret-token"] !== process.env.TELEGRAM_WEBHOOK_SECRET) {
    return json(res, 401, { error: "Unauthorized" });
  }

  let update;
  try {
    update = await readJson(req);
  } catch (error) {
    return json(res, error.statusCode || 400, { error: error.message });
  }

  // Acknowledge Telegram updates that are not ordinary messages.
  const message = update.message;
  if (!message?.chat || !message?.from) return json(res, 200, { ok: true });

  const ownerId = String(process.env.OWNER_TELEGRAM_ID || "");
  const senderId = String(message.from.id);
  if (!ownerId || senderId !== ownerId || message.chat.type !== "private") {
    return json(res, 200, { ok: true });
  }

  if (!process.env.TELEGRAM_BOT_TOKEN) {
    console.error("TELEGRAM_BOT_TOKEN is not configured");
    return json(res, 200, { ok: true });
  }

  const text = String(message.text || "").trim();
  if (!text) {
    await sendTelegram(message.chat.id, "I can handle text messages in this first deployment. Voice-note support with SONIVOX is next.");
    return json(res, 200, { ok: true });
  }

  if (text === "/start") {
    await sendTelegram(message.chat.id,
      "ULTRON online.\n\nI'm your private AI assistant. Send me a message to begin.\n\n/help — capabilities\n/reset — clear temporary conversation context");
    return json(res, 200, { ok: true });
  }

  if (text === "/help") {
    await sendTelegram(message.chat.id,
      "ULTRON v0.2\n\nAvailable: private text chat powered by an AI model.\nPlanned: web search, tools, code sandbox, document analysis, voice notes with SONIVOX and persistent memory.");
    return json(res, 200, { ok: true });
  }

  if (text === "/reset") {
    conversations.delete(String(message.chat.id));
    await sendTelegram(message.chat.id, "Temporary conversation context cleared.");
    return json(res, 200, { ok: true });
  }

  if (!process.env.OPENROUTER_API_KEY) {
    await sendTelegram(message.chat.id, "ULTRON is deployed, but its AI key has not been configured yet.");
    return json(res, 200, { ok: true });
  }

  try {
    const history = conversations.get(String(message.chat.id)) || [];
    const messages = [
      {
        role: "system",
        content: "You are ULTRON, a capable, honest, practical personal AI assistant. Give accurate answers, explain uncertainty, and never claim to have executed tools or accessed files unless you actually have. Keep answers clear and useful."
      },
      ...history,
      { role: "user", content: text }
    ];

    const response = await fetch(OPENROUTER_API, {
      method: "POST",
      headers: {
        "Authorization": `Bearer ${process.env.OPENROUTER_API_KEY}`,
        "Content-Type": "application/json",
        "HTTP-Referer": process.env.PUBLIC_APP_URL || "https://ultron.onrender.com",
        "X-Title": "ULTRON Telegram Assistant"
      },
      body: JSON.stringify({ model: MODEL, messages, temperature: 0.7, max_tokens: 1200 }),
      signal: AbortSignal.timeout(90000)
    });

    const payload = await response.json().catch(() => ({}));
    if (!response.ok) {
      console.error("AI provider returned", response.status, payload?.error?.message || "unknown error");
      await sendTelegram(message.chat.id, "The AI service is temporarily unavailable. Please try again later.");
      return json(res, 200, { ok: true });
    }

    const answer = payload?.choices?.[0]?.message?.content;
    if (typeof answer !== "string" || !answer.trim()) {
      await sendTelegram(message.chat.id, "I couldn't generate a response. Please try again.");
      return json(res, 200, { ok: true });
    }

    const nextHistory = [...history, { role: "user", content: text }, { role: "assistant", content: answer }]
      .slice(-12);
    conversations.set(String(message.chat.id), nextHistory);
    await sendTelegramLong(message.chat.id, answer);
  } catch (error) {
    console.error("Message processing failed:", error.message);
    await sendTelegram(message.chat.id, "I hit a temporary error while processing that message. Please try again.");
  }

  return json(res, 200, { ok: true });
});

server.listen(PORT, "0.0.0.0", () => {
  console.log(`ULTRON listening on port ${PORT}`);
  registerTelegramWebhook().catch(error => {
    console.error("Telegram webhook registration failed:", error.message);
  });
});

async function registerTelegramWebhook() {
  const token = process.env.TELEGRAM_BOT_TOKEN;
  const secret = process.env.TELEGRAM_WEBHOOK_SECRET;
  if (!token || !secret || token.startsWith("REPLACE_") || secret.startsWith("REPLACE_")) {
    console.log("Telegram webhook registration skipped: credentials are missing or placeholders.");
    return;
  }

  const baseUrl = (process.env.PUBLIC_APP_URL || "https://ultron-telegram-ai.onrender.com").replace(/\\/$/, "");
  const response = await fetch(`${TELEGRAM_API}/bot${token}/setWebhook`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({
      url: `${baseUrl}/telegram-webhook`,
      secret_token: secret,
      allowed_updates: ["message"],
      drop_pending_updates: true
    }),
    signal: AbortSignal.timeout(20000)
  });
  const result = await response.json().catch(() => ({}));
  if (!response.ok || !result.ok) {
    throw new Error(result.description || `Telegram API HTTP ${response.status}`);
  }
  console.log("Telegram webhook registered successfully.");
}

function json(res, status, body) {
  res.writeHead(status, { "content-type": "application/json; charset=utf-8" });
  res.end(JSON.stringify(body));
}

function readJson(req) {
  return new Promise((resolve, reject) => {
    let raw = "";
    req.on("data", chunk => {
      raw += chunk;
      if (Buffer.byteLength(raw) > MAX_BODY_BYTES) {
        const error = new Error("Request body too large");
        error.statusCode = 413;
        reject(error);
        req.destroy();
      }
    });
    req.on("end", () => {
      try { resolve(JSON.parse(raw || "{}")); }
      catch { reject(new Error("Invalid JSON")); }
    });
    req.on("error", reject);
  });
}

async function sendTelegram(chatId, text) {
  const response = await fetch(`${TELEGRAM_API}/bot${process.env.TELEGRAM_BOT_TOKEN}/sendMessage`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ chat_id: chatId, text })
  });
  if (!response.ok) console.error("Telegram sendMessage failed:", response.status);
}

async function sendTelegramLong(chatId, text) {
  for (let i = 0; i < text.length; i += 4000) {
    await sendTelegram(chatId, text.slice(i, i + 4000));
  }
}
