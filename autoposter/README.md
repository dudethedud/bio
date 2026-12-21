# autoposter

Pulls top memes and videos from the subreddits you choose and posts them on a schedule to
**X/Twitter, YouTube Shorts, Instagram Reels, Facebook Reels and TikTok**. It uses each platform's
official API. Optional **AI captions** (Claude) and a **web dashboard** to watch and control it.

```
Reddit (PRAW) ──► queue (SQLite) ──► ffmpeg ──► X  (original aspect, image or video)
  filters:                │           │      ├► YouTube Shorts ┐
  score, age, NSFW,       ▼           └─────►├► Instagram Reels│ 1080×1920 vertical mp4,
  keywords, length   AI captions +           ├► Facebook Reels │ blurred background, audio track
                     screening (optional)    └► TikTok         ┘
```

How it works:
- **Harvest:** it reads `hot`, `top`, `rising` or `new` from each subreddit. It keeps only image, gif and
  video posts that pass your filters: minimum score, upvote ratio, maximum age, NSFW, spoilers, blocked
  words or users, and maximum video length. External links such as YouTube or news sites are skipped.
- **Queue:** each platform posts the highest-scoring item it hasn't posted yet. Every post is stored in
  SQLite, so nothing gets posted twice.
- **Schedule:** you set a per-platform `max_per_day` and a `min_gap_minutes` between posts, plus
  quiet hours with a timezone.
- **Media:** images become short vertical videos for platforms that only take video. Videos are
  letterboxed to 9:16 over a blurred copy of themselves and trimmed to platform limits. A silent audio
  track is added when the source has no sound.
- **Captions:** one template per platform. The credit line (`u/author on r/sub`) is always kept, and the
  title is shortened when the caption is too long.
- **Failures:** if a platform fails (expired token, rate limit), the error is recorded and retried on the
  next tick, up to `max_attempts`. One broken platform never blocks the others.

![Dashboard](dashboard-preview.png)

## AI captions and screening (optional)

Set `ai.enabled: true` in `config.yaml` and `ANTHROPIC_API_KEY` in `.env` (or sign in with
`ant auth login`). For each post, Claude looks at the image (or a frame from the video) and the
Reddit title. It then:

- writes a caption for each platform: a punchy line for X, a YouTube title and description, a hook
  for Instagram, Facebook and TikTok, plus relevant hashtags;
- **skips posts that shouldn't be reposted**: sexual content, gore, harassment, private people,
  personal information, politics or tragedies, or another creator's paid content. Turn this off with
  `ai.screening: false`.

There is one request per post. The result is stored in the database and reused for every platform.
The credit line still comes from your templates, with Claude's text in place of `{title}`, so it can't
be dropped. If the API is unreachable, posts go out with the plain templates. Captions are a simple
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
- start a Reddit harvest or a schedule run.

The dashboard listens on `127.0.0.1` only. To reach it from another machine, set `dashboard.host:
0.0.0.0` **and** `DASHBOARD_PASSWORD`, which turns on a browser login (any username). Without a
password it refuses to start on a public address. Over the internet, put it behind HTTPS (for example
a reverse proxy or an SSH tunnel), because the login is sent with every request.

## Setup

```bash
cd autoposter
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt          # ffmpeg must also be installed (apt install ffmpeg / brew install ffmpeg)
cp config.example.yaml config.yaml       # pick subreddits, schedule, captions
cp .env.example .env                     # fill in the credentials below
```

### Credentials (only the platforms you enable)

Before registering apps, upload the privacy, terms and TikTok callback pages in `site/` to your website.
Then use [`docs/app-forms.md`](docs/app-forms.md) for ready-to-paste answers to every registration form.


| Platform | What you need |
|---|---|
| **Reddit** | https://www.reddit.com/prefs/apps → create a **script** app → `REDDIT_CLIENT_ID` and `REDDIT_CLIENT_SECRET`. Set a descriptive `REDDIT_USER_AGENT`. |
| **X** | A developer.x.com project and app with **Read and Write** permission. Put the API key/secret and the *Access Token/Secret* generated for your account into the `X_*` variables. Posting media needs a paid API tier. |
| **YouTube** | In Google Cloud, enable *YouTube Data API v3* and create an OAuth client of type **Desktop app**. Save it as `client_secret.json`, then run `python -m autoposter auth youtube` once and open the link it prints. Uploads from unverified API projects are locked to private until Google audits the project. |
| **Instagram** | A **Professional** (Business/Creator) account and a Meta app with `instagram_content_publish`. Set `IG_USER_ID` and a long-lived `IG_ACCESS_TOKEN`. Use `IG_GRAPH_HOST=graph.instagram.com` if you use Instagram Login instead of Facebook Login. |
| **Facebook** | A Facebook **Page** and a Page access token with `pages_manage_posts` and `pages_read_engagement` → `FB_PAGE_ID`, `FB_PAGE_ACCESS_TOKEN`. Reels are published straight to the Page. |
| **Claude** (AI captions) | `ant auth login`, or an API key from platform.claude.com → `ANTHROPIC_API_KEY`. |
| **TikTok** | A developers.tiktok.com app with the Content Posting API and the `video.publish` scope. Authorize your account once and put the refresh token in `TIKTOK_REFRESH_TOKEN`; access tokens are refreshed automatically. Until TikTok audits the app, posts can only be **private** (`SELF_ONLY`). |

## Usage

```bash
python -m autoposter --dry-run tick        # harvest + convert, log what would be posted, upload nothing
python -m autoposter harvest               # just fill the queue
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

- **Copyright and attribution.** The memes and videos belong to their creators. Credit is on by default;
  keep it. Remove content when asked, and think about restricting the bot to subreddits where reposting
  is welcome, or asking creators for permission.
- **Unoriginal content.** YouTube, Instagram and TikTok limit reach for, and can demonetize, accounts that
  only repost. Adding your own edits or commentary helps.
- **Pacing.** Stay within each platform's API terms and rate limits. The default schedule is deliberately
  modest; raising it a lot can get an account flagged as spam.

## Tests

```bash
pip install pytest && python -m pytest -q   # includes real ffmpeg conversions
```
