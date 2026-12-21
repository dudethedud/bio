# autoposter

Posts memes, art and short clips on a schedule to **X/Twitter, YouTube Shorts, Instagram Reels,
Facebook Reels and TikTok** (TikTok as drafts you publish from the app), using each platform's
official API. Every post credits its creator and can promote your server with `{server}`.
Optional **AI captions and screening** (Claude) and a **web dashboard**.

```
Bluesky (search + artists) ─┐
data/inbox folder ──────────┤
Discord #submit (staff ✅) ─┼─► queue (SQLite) ──► AI screening ──► ffmpeg ──► X, YouTube Shorts,
Reddit (needs API approval) ┘                      + captions                Instagram, Facebook, TikTok drafts
```

## Sources

Set `sources:` in `config.yaml` (any of `bluesky`, `inbox`, `discord`, `reddit`).
Inbox and Discord submissions go into the queue first, oldest first, and wait there until posted;
Bluesky and Reddit posts are ranked by likes/score and drop out after `max_age_hours`.

**Bluesky (finds posts by itself).** Searches the hashtags in `bluesky.search` (top posts) and reads the
accounts in `bluesky.artists`, through Bluesky's official API. Search needs a login: make a Bluesky
account by hand, create an **app password** (Settings → Privacy and security → App passwords) and set
`BLUESKY_HANDLE` / `BLUESKY_APP_PASSWORD`. `artists` work without it, and `only_artists: true` limits the
bot to them (the safest setup: artists who agreed to reposts). A post is only taken if it has a picture
or video, enough likes, no adult or moderation labels (on the post or the author), none of the
`blocked_keywords` (whole words), and neither the post nor the artist's bio says "no reposts", "do not
repost", "DNR" or "don't reupload". Credit: "🎨 @handle on bluesky" (or "🎨 @artist (via @poster on bluesky)" when the post names the artist) plus a link to the original
post on YouTube. Add anyone who asks to `blocked_authors`.

**Discord #submit channel.** Members post memes, art or clips in #submit. A staff member (any role in
`discord.staff_role_ids`) approves one by reacting ✅; a staff ❌ keeps it out, or takes it back out of the
queue. Each picture/gif/video attachment becomes a post. The bot reacts 📥 once it's queued.
Credit goes to the artist the member names in their message (`artist: name`, `art by name` or
`🎨 name`, plus an optional link to the artist), otherwise to the member ("💌 sent in by …").

Setup: discord.com/developers → New Application → **Bot** → Reset Token → `DISCORD_BOT_TOKEN` in `.env`,
and switch on **Message Content Intent** on that page. Invite it with OAuth2 → URL Generator → scope
`bot`, permissions *View Channels*, *Read Message History*, *Add Reactions* and (for `notify_channel_id`)
*Send Messages*. Turn on Developer Mode in Discord (Settings → Advanced) and copy the server, #submit
channel and staff role IDs into `discord:` in `config.yaml`. Pin a note in #submit telling members that
what they post there may be shared on the server's socials with credit.

**Inbox folder.** Drop files into `data/inbox` (jpg, png, webp, gif, mp4, mov, webm). A `.txt` with the
same name (`meme.mp4` + `meme.txt`) gives the caption and credit:
```
when the code finally works
artist: somecreator
https://link.to/their/page
```
A file without a credit line stays in the inbox (and the log says so) until you add one.

**Reddit** (only with Reddit API approval): add `reddit` to `sources` and the `REDDIT_*` keys. The example
config lists SFW furry / femboy / LGBTQ+ meme and art subreddits, `allow_nsfw: false`, and blocks selfie,
photo, fursuit and cosplay posts by flair and title.

## Captions and {server}

Templates support `{title}` (the member's text or Claude's caption), `{credit}` (always kept),
`{server}`, `{server_name}` and `{source}` (artist link). `{server}` becomes `server.link`
(`discord.gg/femboii`) on X, Facebook and YouTube, and `server.in_bio_text` ("server link in bio") on
the `server.link_in_bio` platforms, Instagram and TikTok, where caption links aren't clickable. Put the
invite link in those accounts' bios.

How it works:
- **Reddit:** when enabled, it reads `hot`, `top`, `rising` or `new` from each subreddit. It keeps only image, gif and
  video posts that pass your filters: minimum score, upvote ratio, maximum age, NSFW, spoilers, blocked
  words or users, and maximum video length. External links such as YouTube or news sites are skipped.
- **Queue:** each platform posts the highest-scoring item it hasn't posted yet. Every post is stored in
  SQLite, so nothing gets posted twice.
- **Schedule:** you set a per-platform `max_per_day` and a `min_gap_minutes` between posts, plus
  quiet hours with a timezone.
- **Media:** images become short vertical videos for platforms that only take video. Videos are
  letterboxed to 9:16 over a blurred copy of themselves and trimmed to platform limits. A silent audio
  track is added when the source has no sound.
- **Captions:** one template per platform. The credit line (`{credit}`) is always kept, and the
  title is shortened when the caption is too long.
- **Failures:** if a platform fails (expired token, rate limit), the error is recorded and retried on the
  next tick, up to `max_attempts`. One broken platform never blocks the others.

![Dashboard](dashboard-preview.png)

## Free screening on your computer (no key)

Set `ai.provider: local` and run `pip install -r requirements-local-ai.txt` once. Every picture (and 5
frames of every video or gif) goes through two free open models on your own computer, downloaded once
from Hugging Face into `data/models` (~700 MB, run with ONNX Runtime, no PyTorch): an NSFW detector and CLIP, which tells drawings, memes and game screenshots apart
from photos of real people, fursuiters or cosplayers and from revealing pictures. It's strict: unsure
means skip. It writes no captions; posts use the templates, the artist's text or `captions.fallback_lines`.

With `review.required: true`, found posts are screened right after each check and then wait on the
dashboard for you to press **✅ Approve**. Inbox files count as approved.

## AI captions and screening with Claude (optional, paid)

Set `ai.enabled: true`, `ai.provider: claude` in `config.yaml` and `ANTHROPIC_API_KEY` in `.env` (or sign in with
`ant auth login`). For each post, Claude looks at the image (or a frame from the video) and the
Reddit title. It then:

- writes a caption for each platform: a punchy line for X, a YouTube title and description, a hook
  for Instagram, Facebook and TikTok, plus relevant hashtags;
- **skips posts that shouldn't be reposted**: sexual or suggestive content, gore, harassment, private
  people, personal information, politics or tragedies, or another creator's paid content. With
  `ai.block_real_people: true` (default) it also skips selfies, fursuit photos, cosplay and IRL clips of
  people. `ai.extra_rules` adds your own rules. Turn screening off with `ai.screening: false`.
- with `ai.require_screening: true` (default), **nothing is posted unscreened**: if Claude can't be
  reached, posts wait for the next run instead of going out with plain templates.

There is one request per post. The result is stored in the database and reused for every platform.
The credit line still comes from your templates, with Claude's text in place of `{title}`, so it can't
be dropped. Captions are a simple
task, so `effort: low` is the default; raise it if you want more careful screening.

## Dashboard

```bash
python -m autoposter dashboard             # http://127.0.0.1:8000
python -m autoposter run --dashboard       # scheduler + dashboard in one process
```

From the dashboard you can:
- see what each platform posted in the last 24h and when its next slot is;
- pause or resume each platform, or everything at once;
- browse the queue with thumbnails, AI captions and per-platform results;
- **post a specific item now**, skip or unskip posts, and retry failed uploads;
- see the caption to paste for each TikTok draft (with a Copy button);
- check the sources for new posts, or start a schedule run.

The dashboard listens on `127.0.0.1` only. To reach it from another machine, set `dashboard.host:
0.0.0.0` **and** `DASHBOARD_PASSWORD`, which turns on a browser login (any username). Without a
password it refuses to start on a public address. Over the internet, put it behind HTTPS (for example
a reverse proxy or an SSH tunnel), because the login is sent with every request.

## Setup

```bash
cd autoposter
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt          # ffmpeg must also be installed (apt install ffmpeg / brew install ffmpeg)
cp config.example.yaml config.yaml       # sources, Discord IDs, schedule, captions
cp .env.example .env                     # fill in the credentials below
```

On Windows (PowerShell):
```
winget install -e --id Python.Python.3.12
winget install -e --id Gyan.FFmpeg
cd autoposter
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy config.example.yaml config.yaml
copy .env.example .env
```

### Credentials (only the platforms you enable)

Before registering apps, upload the privacy, terms and TikTok callback pages in `site/` to your website.
Then use [`docs/app-forms.md`](docs/app-forms.md) for ready-to-paste answers to every registration form.


| Platform | What you need |
|---|---|
| **Discord** (#submit) | A bot token → `DISCORD_BOT_TOKEN`, with Message Content Intent on (see Sources above). |
| **Reddit** (optional) | Needs Reddit API approval. https://www.reddit.com/prefs/apps → create a **script** app → `REDDIT_CLIENT_ID` and `REDDIT_CLIENT_SECRET`. Set a descriptive `REDDIT_USER_AGENT`. |
| **X** | A developer.x.com project and app with **Read and Write** permission. Put the API key/secret and the *Access Token/Secret* generated for your account into the `X_*` variables. Posting media needs a paid API tier. |
| **YouTube** | In Google Cloud, enable *YouTube Data API v3* and create an OAuth client of type **Desktop app**. Save it as `client_secret.json`, then run `python -m autoposter auth youtube` once and open the link it prints. Uploads from unverified API projects are locked to private until Google audits the project. |
| **Instagram** | A **Professional** (Business/Creator) account and a Meta app with `instagram_business_content_publish`. Set `IG_USER_ID` and a long-lived `IG_ACCESS_TOKEN`, with `IG_GRAPH_HOST=graph.instagram.com` for Instagram Login (`graph.facebook.com` for Facebook Login). The bot **renews the token by itself** every `instagram.refresh_token_days` (default 7; tokens last 60 days) and keeps the newest in `data/instagram_token.json`. Facebook Login tokens also need `META_APP_ID` / `META_APP_SECRET` for renewal. |
| **Facebook** | A Facebook **Page** and a Page access token with `pages_manage_posts` and `pages_read_engagement` → `FB_PAGE_ID`, `FB_PAGE_ACCESS_TOKEN`. Reels are published straight to the Page. |
| **Claude** (AI captions) | `ant auth login`, or an API key from platform.claude.com → `ANTHROPIC_API_KEY`. |
| **TikTok** | A developers.tiktok.com app with Login Kit + Content Posting API, scope `video.upload`, redirect URI `https://femboii.com/tiktok/callback/`. Put `TIKTOK_CLIENT_KEY` / `TIKTOK_CLIENT_SECRET` in `.env` and run `python -m autoposter auth tiktok` once: it opens TikTok, you allow access, copy the code from the callback page and paste it. Tokens then refresh by themselves. Videos go to your **TikTok drafts/inbox**: open TikTok, paste the caption (sent to `discord.notify_channel_id` and shown on the dashboard), pick a sound and publish. No app audit needed. (`captions.platforms.tiktok.mode: direct` uses `video.publish` instead, private-only until audited.) |

## Usage

```bash
python -m autoposter --dry-run tick        # check sources + convert, log the captions, upload nothing
python -m autoposter harvest               # just fill the queue (Discord, inbox, Reddit)
python -m autoposter auth tiktok           # one-time TikTok login (auth youtube for YouTube)
python -m autoposter post twitter          # post the best queued item to X right now
python -m autoposter status                # queue size, next slot per platform, recent posts/errors
python -m autoposter run                   # run forever (wakes every schedule.interval_minutes)
python -m autoposter run --dashboard       # same, plus the web dashboard
```

Run it 24/7 with **one** of:

```bash
# cron (every 30 min)
*/30 * * * * cd /path/to/autoposter && .venv/bin/python -m autoposter tick >> data/log.txt 2>&1

# docker (runs the scheduler + dashboard; set dashboard.host: 0.0.0.0 and DASHBOARD_PASSWORD)
docker build -t autoposter . && docker run -d --restart unless-stopped --env-file .env \
  -p 127.0.0.1:8000:8000 -v $PWD/data:/app/data -v $PWD/config.yaml:/app/config.yaml autoposter
```

Keep `data/` between runs: it holds the queue database and the OAuth tokens.

## Read this before running it

- **Copyright and attribution.** The memes, art and videos belong to their creators. Credit is on every
  post; keep it. Remove content when asked, prefer art whose artist agreed to be shared, and ask members
  to name the artist when they submit someone else's work.
- **Unoriginal content.** YouTube, Instagram and TikTok limit reach for, and can demonetize, accounts that
  only repost. Adding your own edits or commentary helps.
- **Pacing.** Stay within each platform's API terms and rate limits. The default schedule is deliberately
  modest; raising it a lot can get an account flagged as spam.

## Tests

```bash
pip install pytest && python -m pytest -q   # includes real ffmpeg conversions
```
