# ULTRON

Private Telegram AI assistant, deployed as a Node.js web service on Render.

## Current stage

- Private, owner-only Telegram text chat
- OpenRouter-compatible AI endpoint (default model router: `openrouter/free`)
- Short in-memory conversation context (cleared on restart or /reset)
- Telegram webhook secret validation
- Health endpoint at `/`

Planned: controlled web search, tool execution in an isolated sandbox, document analysis, persistent memory, speech-to-text, and SONIVOX text-to-speech voice notes. Phone calls are intentionally deferred.

## Required environment variables

Set these in the Render service Environment page. Never commit their values.

- `TELEGRAM_BOT_TOKEN` — token from BotFather
- `OWNER_TELEGRAM_ID` — your numeric Telegram user ID
- `TELEGRAM_WEBHOOK_SECRET` — random secret (5–256 chars; Telegram allows letters, digits, underscores and hyphens)
- `OPENROUTER_API_KEY` — API key from OpenRouter
- `OPENROUTER_MODEL` — optional; defaults to `openrouter/free`
- `PUBLIC_APP_URL` — optional; public Render URL used as an API request referer

## Deploy on Render

- Runtime: Node
- Build command: `npm install`
- Start command: `npm start`
- Health check path: `/`

Render supplies `PORT` automatically.

## Configure Telegram webhook

After deployment and after setting the required environment variables, register the webhook using Telegram's `setWebhook` endpoint:

- URL: `https://api.telegram.org/bot<TELEGRAM_BOT_TOKEN>/setWebhook`
- Form fields:
  - `url=https://<your-render-service>.onrender.com/telegram-webhook`
  - `secret_token=<TELEGRAM_WEBHOOK_SECRET>`

Do not put the bot token or webhook secret in GitHub, screenshots, or public messages.

## Free-tier notes

OpenRouter free models are rate-limited and availability can change. Render free web services can sleep when idle, so the first request after inactivity may be delayed. Neither service is an unlimited or guaranteed production SLA.

## Local development

```bash
npm install
npm start
```
