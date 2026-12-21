# App registration: what to put in each form

Copy and paste these answers when you register the developer apps. They describe what the bot really
does. Keep them accurate: reviewers compare your answers with what the app does and with your
privacy policy, and a mismatch is the most common reason apps get rejected.

**Upload the pages first.** The files in `autoposter/site/` go on femboii.com so these URLs work:

| Page | URL | File |
|---|---|---|
| Privacy policy | `https://femboii.com/privacy/` | `site/privacy/index.html` |
| Terms of service | `https://femboii.com/terms/` | `site/terms/index.html` |
| Data deletion (Meta asks for it) | `https://femboii.com/privacy/#data-deletion` | same page |
| TikTok redirect URL | `https://femboii.com/tiktok/callback/` | `site/tiktok/callback/index.html` + `callback.js` |
| Stylesheet | `https://femboii.com/soft-pages.css` | `site/soft-pages.css` |

Open each URL in a private window to check it loads before you submit any form. The pages use a
contact link to `discord.gg/femboii`. Some forms also ask for a contact **email**: use one you check,
such as a dedicated Gmail for the project, not a personal one you don't want shown.

---

## Short descriptions (reuse anywhere)

**App name:** `soft hearts poster` (avoid "femboy" and platform names such as "TikTok" in app names;
reviewers flag both)

**One-liner:**
> Posting tool for the soft hearts community's own social accounts. Publishes credited memes, art and short clips to our accounts on a schedule.

**Longer description:**
> soft hearts poster is an internal tool run by the staff of the soft hearts Discord community (femboii.com). It publishes SFW memes, art and short video clips, chosen by our team or submitted by community members with permission, to the community's own accounts on X, YouTube, Instagram, Facebook and TikTok. Each post credits its creator. The app only posts to accounts we own and operate; it doesn't post for other users, read other users' data, send messages, or collect follower information. Access tokens are stored only on our server. Creators can ask for removal at any time through our Discord.

---

## Meta (Facebook Page + Instagram), developers.facebook.com

| Field | Answer |
|---|---|
| App type / use case | "Other" → **Business**. Then add the **Instagram** product ("API setup with Instagram login") and the Facebook Pages permissions. |
| Display name | `soft hearts poster` |
| App contact email | your project email |
| Privacy policy URL | `https://femboii.com/privacy/` |
| Terms of service URL | `https://femboii.com/terms/` |
| User data deletion | "Data deletion instructions URL" → `https://femboii.com/privacy/#data-deletion` |
| Category | Entertainment |
| App icon | 1024×1024 PNG of your logo |

You **don't need App Review** to post to accounts that have a role on the app (you as admin, your
Page, and your Instagram account added as a tester). Leave the app in **Development** mode. If Meta
ever asks how a permission is used:

- **pages_manage_posts:** "Publishes Reels to our own Facebook Page (soft hearts) from our posting tool. Only our Page is used."
- **pages_read_engagement / pages_show_list:** "Used to find our own Page and its access token so the tool can post to it."
- **instagram_business_content_publish:** "Publishes Reels to our own Instagram professional account. No other accounts are accessed."

---

## Google / YouTube, console.cloud.google.com

**OAuth consent screen**

| Field | Answer |
|---|---|
| User type | External |
| App name | `soft hearts poster` |
| User support email | your project email |
| App logo | optional (adding one triggers a logo review, so leave it out at first) |
| App home page | `https://femboii.com/` |
| Privacy policy | `https://femboii.com/privacy/` |
| Terms of service | `https://femboii.com/terms/` |
| Authorized domains | `femboii.com` |
| Developer contact | your project email |
| Scopes | `https://www.googleapis.com/auth/youtube.upload` |
| Test users | the Google account that owns the YouTube channel |

Then click **Publish app**. While it's left in "Testing", the login expires every 7 days.

**Scope justification** (if asked):
> The app uploads short videos (YouTube Shorts) to our own channel, soft hearts, from our scheduling tool. youtube.upload is the narrowest scope that allows uploading. We don't read, edit or delete any other content, and only our channel is connected.

**Domain:** Google wants proof you own `femboii.com`. Verify it in **Google Search Console** (add a
DNS TXT record at your domain registrar) using the same Google account.

**Uploads stay private** until the project passes YouTube's API audit. When you're ready, fill in the
"YouTube API Services – Audit and Quota Extension Form" (search that name on support.google.com).
Answers:
- *What does your app do?* Use the longer description above.
- *Who are the users?* "Only our own team. The app posts to one channel that we own."
- *How is YouTube data used?* "We only upload videos to our channel. We don't display, store or analyze other YouTube data."

---

## X (Twitter), developer.x.com

**"Describe all of your use cases of X's data and API"** (they want 250+ characters):
> We run the X account of the soft hearts online community. Our posting tool publishes our own posts (SFW memes, art and short clips, with credit to each creator) to that single account on a schedule, using the API to upload media and create posts. We don't read, analyze, store or redistribute other users' posts or data, we don't send messages, follow accounts or automate likes/replies, and we don't display X content outside X. Only our own account is used.

| Question | Answer |
|---|---|
| Will you analyze X data? | No |
| Will you use Tweet, Retweet, Like, Follow or DM functionality? | Yes, **Tweet** only: posting our own posts with media to our account |
| Will you display X content off X? | No |
| Will a government entity access the data? | No |
| App permissions (after creating) | **Read and write** |
| Callback URL / website (required field) | `https://femboii.com/` |

---

## TikTok, developers.tiktok.com

| Field | Answer |
|---|---|
| App name | `soft hearts poster` |
| Category | Entertainment |
| Description | Use the one-liner above |
| Terms of Service URL | `https://femboii.com/terms/` |
| Privacy Policy URL | `https://femboii.com/privacy/` |
| Platform | **Web**, website URL `https://femboii.com/` |
| Products | **Login Kit** + **Content Posting API** |
| Scopes | `user.info.basic`, `video.upload` (the bot uploads to your drafts) |
| Redirect URI (Login Kit) | `https://femboii.com/tiktok/callback/` |

TikTok asks you to **verify the domain** (a file or DNS record). Do that for `femboii.com`.

**Read this before applying for the audit.** TikTok's posting guidelines expect the person posting to
choose the privacy level, see a preview and confirm each post in the app's interface. A bot that
publishes on a timer with nobody watching is unlikely to pass the audit, so Direct Post would stay
**private-only** for you.

The approach that does work: use **Upload to drafts** (the `video.upload` scope). The bot uploads each
video to your TikTok drafts or inbox, then you open TikTok on your phone and tap publish, which also
lets you pick the sound and add trending audio. No audit is needed for this, and posts go out
publicly. **The bot now does this by default** (`captions.platforms.tiktok.mode: drafts`). After the app
is set up, run `python -m autoposter auth tiktok` once to connect your account.

If you later want Direct Post (`mode: direct`, scope `video.publish`) and apply for the audit, describe it honestly:
> soft hearts poster publishes short, SFW, credited clips to our community's own TikTok account. Our staff curate each video and caption in our tool before it is scheduled. The app only posts to our own account, which our team owns and operates.

TikTok will also want a **demo video** of the posting flow, recorded in the sandbox.

---

## Anthropic (AI captions), platform.claude.com

No form to fill in: sign in, add billing, and create an API key (or run `ant auth login`).
