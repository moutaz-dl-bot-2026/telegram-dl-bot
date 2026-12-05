# Telegram downloader bot

يبعتله لينك فيديو/صوت/صورة ويرجّع الملف (حد 50 ميجا).

## Run locally (polling)

```
pip install -r requirements.txt
export BOT_TOKEN=123456:ABC...
python bot.py --poll
```

## Deploy on Render (Docker web service, free plan)

- New → Web Service → this repo → Runtime: Docker.
- - Env vars:
  -   - `BOT_TOKEN` (from BotFather)
      - - Render sets `RENDER_EXTERNAL_URL` and `PORT` automatically; the bot uses them for the webhook.
        - - Free plan sleeps after 15 min idle; first message after sleep can take ~1 min (Telegram retries the webhook).
