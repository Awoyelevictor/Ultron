# ULTRON — Private Telegram AI Assistant

ULTRON is a private, Telegram-first AI assistant built on Cloudflare Workers and Workers AI.

## Current status

Version 0.1.0 provides:
- Telegram webhook integration
- Owner-only private-chat access control
- Qwen 3.8 27B text chat through Workers AI
- Basic commands: /start, /help, /reset
- Health endpoint at /

Planned capabilities:
- Web search with source links
- Image, document and video analysis
- Persistent conversation memory
- Sandboxed code execution using Cloudflare Dynamic Workers
- Multi-step agent tool calling

## Requirements

- Cloudflare account with Workers AI enabled
- Telegram bot created with @BotFather
- Node.js and npm for local development
- Wrangler CLI (installed through npm)

## Configure secrets

Install dependencies:

```bash
npm install
```

Set production secrets (never commit these values):

```bash
npx wrangler secret put TELEGRAM_BOT_TOKEN
npx wrangler secret put OWNER_TELEGRAM_ID
npx wrangler secret put TELEGRAM_WEBHOOK_SECRET
```

For local development, copy `.dev.vars.example` to `.dev.vars` and fill in the values.

Your Telegram numeric user ID is not your username. Obtain it from a trusted Telegram user-ID bot or a small temporary getUpdates setup before enabling the webhook.

## Deploy

```bash
npm run deploy
```

Copy the deployed Worker URL, then register the Telegram webhook:

```bash
curl -X POST "https://api.telegram.org/bot<TELEGRAM_BOT_TOKEN>/setWebhook" \
  -d "url=https://<YOUR_WORKER_DOMAIN>/telegram-webhook" \
  -d "secret_token=<TELEGRAM_WEBHOOK_SECRET>"
```

The webhook secret must match the Cloudflare secret exactly. Do not publish the bot token or webhook secret.

## Security model

- Only the configured numeric Telegram owner ID is allowed.
- Only Telegram private chats are accepted.
- Telegram webhook requests must include the configured secret header.
- Generated code execution is NOT enabled in this initial version. It will be added through a separate isolated sandbox with strict limits and no inherited secrets.

## Free-tier note

Cloudflare Workers AI currently has a daily free allocation, subject to Cloudflare's published limits and model availability. Free service is not unlimited; requests can fail after the daily allowance is exhausted.

## License

All rights reserved unless a license is added by the repository owner.
