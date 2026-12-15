# Free hosting for @Khankhan55_bot (checked 2026-12-15)

Railway trial expired ~2026-12-10; both Railway apps return 404.
Bot code now supports two modes (env `BOT_MODE`):
- `polling` (default): needs an always-on process.
- `webhook`: needs `WEBHOOK_URL=https://<host>` (+ optional
  `WEBHOOK_SECRET`); `PORT` is read from env (Render sets it).
  Telegram wakes a sleeping host by POSTing the update.

## Ranked free routes
1. **Render Free (recommended, deployable now)** — no card,
   512 MB RAM, 750 instance-hours/month, spins down after
   15 min without inbound traffic, ~1 min wake. Webhook mode
   fits; first message after idle waits ~1 min. A keep-alive
   ping every 10-14 min keeps it awake within the 750 h
   (744 h in a 31-day month) but leaves no margin and Render
   may restart free services anytime; in-memory conversation
   state and the background APK-delivery task are lost on
   restart/spin-down (pending deliveries recover on startup
   from the repo record). `render.yaml` is prepared.
2. **serv00 (best truly always-on, if account approved)** —
   free, no card, SSH, 512 MB RAM, 15 processes, processes
   do not sleep; polling mode unchanged. Manual review up
   to 72 h, near account cap, delete after 90 days without
   panel/SSH login, no SLA, terms say website/email/repo
   hosting only. Owner application was under review; no
   approval email found in Gmail 2026-12-15.
3. **PythonAnywhere free (existing account)** — one web app
   already used by AjmeerCut admin; both could share one
   Flask app with separate routes, but free = 1 worker,
   100 CPU-sec/day, allowlisted outbound (api.telegram.org
   is allowlisted; api.github.com unverified), monthly
   renewal click, no always-on tasks. Background delivery
   thread reliability in a WSGI worker is doubtful.
   Not recommended as primary.
4. **Muse VM (temporary only)** — polling works today, but
   not permanent/shareable-reliable; same caveat as
   Voice Changer.
5. **Not viable free**: Koyeb (card + $29 hold, sleeps 1 h),
   Fly.io (no-card = $1/7 days, machines stop after 5 min;
   $5/mo needs card), Hugging Face Docker Spaces (PRO $9/mo
   to create), Replit (free plan closed to new accounts;
   Reserved VM $15/mo), AeonFree/InfinityFree (PHP only).

## Owner must provide (Secure Vault, never chat)
- Bot token for @Khankhan55_bot: from Railway env if the
  project still exists in the dashboard, else BotFather
  /revoke + new token (also kills the duplicate instance).
- GitHub token with repo + Actions access to
  AJMEERKHAN5/Telegram-bot (contents write, workflow
  dispatch, artifact download), unless the old Railway
  env value can be recovered.
- Render account sign-in (GitHub login AJMEERKHAN5) or
  approval for Muse to create it with his GitHub.

## Deploy steps once tokens exist
1. Push webhook mode + render.yaml to main.
2. Render: New > Blueprint/Web Service from the repo,
   Free plan; set env BOT_TOKEN, GITHUB_TOKEN,
   WEBHOOK_SECRET; deploy; copy the onrender.com URL into
   WEBHOOK_URL; redeploy (bot registers the webhook).
3. Test /start as owner (bypasses gate), then a non-owner
   account (must see 4 channel join buttons), then one
   small HTML build end to end.
4. Optional keep-alive ping every 12 min from Muse cron.
