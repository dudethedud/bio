# autoposter

Pulls top memes and videos from the subreddits you choose and posts them on a schedule to
**X/Twitter, YouTube Shorts, Instagram Reels and TikTok**. It uses each platform's official API.

```
Reddit (PRAW) ──► queue (SQLite) ──► ffmpeg ──► X  (original aspect, image or video)
  filters:                            │      ├► YouTube Shorts ┐
  score, age, NSFW,                   └─────►├► Instagram Reels├ 1080×1920 vertical mp4,
  keywords, length                           └► TikTok         ┘ blurred background, audio track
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

## Setup

```bash
cd autoposter
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt          # ffmpeg must also be installed (apt install ffmpeg / brew install ffmpeg)
cp config.example.yaml config.yaml       # pick subreddits, schedule, captions
cp .env.example .env                     # fill in the credentials below
```

### Credentials (only the platforms you enable)

| Platform | What you need |
|---|---|
| **Reddit** | https://www.reddit.com/prefs/apps → create a **script** app → `REDDIT_CLIENT_ID` and `REDDIT_CLIENT_SECRET`. Set a descriptive `REDDIT_USER_AGENT`. |
| **X** | A developer.x.com project and app with **Read and Write** permission. Put the API key/secret and the *Access Token/Secret* generated for your account into the `X_*` variables. Posting media needs a paid API tier. |
| **YouTube** | In Google Cloud, enable *YouTube Data API v3* and create an OAuth client of type **Desktop app**. Save it as `client_secret.json`, then run `python -m autoposter auth youtube` once and open the link it prints. Uploads from unverified API projects are locked to private until Google audits the project. |
| **Instagram** | A **Professional** (Business/Creator) account and a Meta app with `instagram_content_publish`. Set `IG_USER_ID` and a long-lived `IG_ACCESS_TOKEN`. Use `IG_GRAPH_HOST=graph.instagram.com` if you use Instagram Login instead of Facebook Login. |
| **TikTok** | A developers.tiktok.com app with the Content Posting API and the `video.publish` scope. Authorize your account once and put the refresh token in `TIKTOK_REFRESH_TOKEN`; access tokens are refreshed automatically. Until TikTok audits the app, posts can only be **private** (`SELF_ONLY`). |

## Usage

```bash
python -m autoposter --dry-run tick        # harvest + convert, log what would be posted, upload nothing
python -m autoposter harvest               # just fill the queue
python -m autoposter post twitter          # post the best queued item to X right now
python -m autoposter status                # queue size, next slot per platform, recent posts/errors
python -m autoposter run                   # run forever (wakes every schedule.interval_minutes)
```

Run it 24/7 with **one** of:

```bash
# cron (every 30 min)
*/30 * * * * cd /path/to/autoposter && .venv/bin/python -m autoposter tick >> data/log.txt 2>&1

# docker
docker build -t autoposter . && docker run -d --restart unless-stopped --env-file .env \
  -v $PWD/data:/app/data -v $PWD/config.yaml:/app/config.yaml autoposter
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
