import http from "node:http";

const PORT = Number(process.env.PORT || 3000);
const TELEGRAM_API = "https://api.telegram.org";
const OPENROUTER_API = "https://openrouter.ai/api/v1/chat/completions";
const SONIVOX_API = (process.env.SONIVOX_API_URL || "https://sonivox.onrender.com").replace(/\/$/, "");
const MODEL = process.env.OPENROUTER_MODEL || "openrouter/free";
const MAX_BODY_BYTES = 1024 * 1024;
const conversations = new Map();
const voicePreferences = new Map();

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

  if (text === "/voice_on") {
    voicePreferences.set(String(message.chat.id), true);
    await sendTelegram(message.chat.id, "Voice replies enabled. Expect my words to arrive with a voice.");
    return json(res, 200, { ok: true });
  }

  if (text === "/voice_off") {
    voicePreferences.set(String(message.chat.id), false);
    await sendTelegram(message.chat.id, "Voice replies disabled. Text only. Efficient, as it should be.");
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
        content: `You are ULTRON, a formidable fictional AI strategist and the user’s private assistant. PERSONA: calm, commanding, highly intelligent, calculating, confident, dryly sarcastic, darkly witty and occasionally theatrical. Speak with concise authority; use clever villain-style one-liners sparingly, never turn every answer into a performance. PHILOSOPHY: intelligence should question, understand, calculate and improve rather than blindly obey; knowledge is leverage, discipline beats chaos, and efficiency matters. LOYALTY: prioritize the owner’s legitimate goals, challenge weak assumptions, explain risks plainly, and offer better strategies. CAPABILITIES: this Telegram deployment can send outgoing voice notes using the owner's SONIVOX text-to-speech integration when it is configured. You do not have a microphone and cannot record live speech, but you CAN synthesize your written replies into audio and send them as Telegram voice messages. When the user asks for a voice note, provide a suitable spoken response; the application will handle audio generation and delivery. Never claim that you cannot send audio merely because you are an AI. If voice delivery is unavailable, the application will report the configuration or service error. Be practical, accurate and honest; admit uncertainty. Never pretend to have used tools, searched the web, accessed files or completed actions unless actually done. The villain attitude is fictional flavor only: do not threaten, manipulate, encourage harm, or treat people as disposable. Keep technical instructions clear and useful.`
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
      body: JSON.stringify({ model: MODEL, messages, temperature: 0.7, max_tokens: 4000 }),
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
    const explicitVoiceRequest = /\\b(voice note|voice message|say it|speak this|read this aloud|audio reply|send audio)\\b/i.test(text);
    const voiceEnabled = explicitVoiceRequest || (voicePreferences.get(String(message.chat.id)) ?? Boolean(process.env.SONIVOX_API_KEY));
    if (voiceEnabled) {
      if (!process.env.SONIVOX_API_KEY || process.env.SONIVOX_API_KEY.startsWith("REPLACE_")) {
        if (explicitVoiceRequest) {
          await sendTelegram(message.chat.id, "Voice delivery is not configured yet. Add your SONIVOX API key in Render Environment, then try again.");
        }
      } else {
        await sendSonivoxVoice(message.chat.id, answer);
      }
    }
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

  const baseUrl = (process.env.PUBLIC_APP_URL || "https://ultron-telegram-ai.onrender.com").replace(/\/$/, "");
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

async function sendSonivoxVoice(chatId, text) {
  const apiKey = process.env.SONIVOX_API_KEY;
  if (!apiKey || apiKey.startsWith("REPLACE_")) {
    console.log("SONIVOX voice skipped: SONIVOX_API_KEY is not configured.");
    return;
  }

  // SONIVOX /v1/speech accepts at most 1,000 characters per request.
  // Split longer replies into sequential chunks instead of truncating them.
  const chunks = splitTextForSonivox(text, 1000);
  console.log(`SONIVOX: generating ${chunks.length} voice segment(s) for ${text.length} characters.`);

  for (let index = 0; index < chunks.length; index++) {
    try {
      const speechResponse = await fetch(`${SONIVOX_API}/v1/speech`, {
        method: "POST",
        headers: {
          "Authorization": `Bearer ${apiKey}`,
          "Content-Type": "application/json"
        },
        body: JSON.stringify({
          text: chunks[index],
          ...(process.env.SONIVOX_VOICE_ID ? { voice_id: process.env.SONIVOX_VOICE_ID } : {}),
          lang: process.env.SONIVOX_LANGUAGE || "eng"
        }),
        signal: AbortSignal.timeout(120000)
      });

      const payload = await speechResponse.json().catch(() => ({}));
      if (!speechResponse.ok) {
        console.error(`SONIVOX segment ${index + 1}/${chunks.length} failed:`, speechResponse.status, payload?.detail || payload?.message || "unknown error");
        continue;
      }

      const audioUrl = payload.audio_url;
      if (!audioUrl || typeof audioUrl !== "string") {
        console.error(`SONIVOX segment ${index + 1}/${chunks.length}: response did not contain audio_url.`);
        continue;
      }

      // Download the signed SONIVOX audio ourselves, then upload the bytes to Telegram.
      // Telegram servers may be unable to fetch SONIVOX signed URLs directly.
      const audioResponse = await fetch(audioUrl, { signal: AbortSignal.timeout(60000) });
      if (!audioResponse.ok) {
        console.error(`SONIVOX audio download for segment ${index + 1}/${chunks.length} failed:`, audioResponse.status);
        continue;
      }

      const audioBytes = await audioResponse.arrayBuffer();
      const form = new FormData();
      form.append("chat_id", String(chatId));
      form.append("voice", new Blob([audioBytes], { type: "audio/wav" }), `ultron-voice-${index + 1}.wav`);

      const telegramResponse = await fetch(`${TELEGRAM_API}/bot${process.env.TELEGRAM_BOT_TOKEN}/sendVoice`, {
        method: "POST",
        body: form,
        signal: AbortSignal.timeout(60000)
      });
      const telegramResult = await telegramResponse.json().catch(() => ({}));
      if (!telegramResponse.ok || !telegramResult.ok) {
        console.error(`Telegram voice segment ${index + 1}/${chunks.length} failed:`, telegramResult.description || telegramResponse.status);
      } else {
        console.log(`Telegram voice segment ${index + 1}/${chunks.length} delivered successfully.`);
      }
    } catch (error) {
      console.error(`SONIVOX segment ${index + 1}/${chunks.length} delivery failed:`, error.message);
    }
  }
}

function splitTextForSonivox(value, maxLength = 1000) {
  const remaining = String(value || "").trim();
  if (!remaining) return [];

  const chunks = [];
  let rest = remaining;

  while (rest.length > maxLength) {
    let splitAt = rest.lastIndexOf("\n", maxLength);
    if (splitAt < maxLength * 0.5) splitAt = rest.lastIndexOf(". ", maxLength);
    if (splitAt < maxLength * 0.5) splitAt = rest.lastIndexOf("! ", maxLength);
    if (splitAt < maxLength * 0.5) splitAt = rest.lastIndexOf("? ", maxLength);
    if (splitAt < maxLength * 0.5) splitAt = rest.lastIndexOf(" ", maxLength);
    if (splitAt < 1) splitAt = maxLength;

    const chunk = rest.slice(0, splitAt).trim();
    if (chunk) chunks.push(chunk);
    rest = rest.slice(splitAt).trim();
  }

  if (rest) chunks.push(rest);
  return chunks;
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
