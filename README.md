# Clipbot 0.1.0-beta

Share a playable video in a one-to-one Telegram chat. Type `@YourBot https://…` and tap **Video teilen**. Clipbot uses yt-dlp and FFmpeg independently of Retriever. Use a separate Telegram token when running both bots. The current bot interface is German.

## Dockge / Docker Compose (Linux amd64)

1. Create a bot with [BotFather](https://t.me/BotFather) using /newbot. Enable /setinline and set /setinlinefeedback to 100%. The inline button starts the job manually if feedback never arrives.
2. Paste [compose.yaml](compose.yaml) into Dockge. Both services use `ghcr.io/3115a083/clipbot:latest`. If the package is private, sign in to GHCR first or paste [compose.source.yaml](compose.source.yaml) for a direct build from GitHub without a registry login.
3. Put the following in the stack's private .env. Keep it out of Git. Start with USERS empty. Each user opens the bot privately and sends /start or /id. Only their own numeric ID is shown. No downloads run until IDs are configured.

```dotenv
BOT_TOKEN=
USERS=
MAX_SECONDS=600
STAGING_CHAT=
```

4. Set `USERS=12345678,87654321` using real user IDs and recreate the stack. Both users can now share in private chats and Saved Messages. Telegram provides no recipient ID for inline queries. Approval permits sharing with any private recipient.
5. Update the image deployment with `docker compose pull && docker compose up -d`. Set CLIPBOT_TAG to a known sha-<full commit> tag to roll back. Source builds follow main and require rebuilding.

## Data flow and limits

Telegram sends queries while typing. A selection starts a job. Each result is bound to the requester for 15 minutes. The worker handles one job plus six waiting. A restart discards pending jobs. The bot silently stages a temporary video in the sender’s bot conversation, edits the inline message using the resulting file ID and attempts to delete the staging post. A failed cleanup can leave a copy. Optionally set STAGING_CHAT to a private channel’s negative ID with post and delete permissions. Do not submit confidential URLs.

All installed yt-dlp extractors are available. No site allowlist. Only individual public HTTP(S) videos on ports 80/443 over IPv4. No login cookies, live streams or DRM support. Site restrictions, geographic blocks and extractor changes can prevent downloads. Limit of 256 characters per inline query, 350 MiB per input stream, 1 GiB temporary storage, 49 MB MP4 output and 600 seconds by default. Share only media you have permission to share.

No inbound ports. The bot runs on an internal network and uses the gateway for outbound requests. The gateway checks resolved IPv4 addresses before connecting. Keep both services isolated from other stacks and block access to private network resources at the firewall. Never expose the proxy. The gateway receives no bot token.

## Development

Run `docker build -t clipbot:test .` for the offline media integration test with simulated Telegram calls and the unit suite. Requires Docker with BuildKit. In a Python 3.12 environment with FFmpeg, install dependencies with `pip install --require-hashes -r requirements.txt`. Run `python -m unittest -v` and `python integration.py`. After reviewing updates in requirements.in, regenerate the lock with `uv pip compile --generate-hashes --no-emit-index-url --no-annotate --no-header requirements.in -o requirements.txt`. Pull requests validate the image. Only the main branch publishes to GHCR.
