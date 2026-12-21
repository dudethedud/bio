"""Free picture screening that runs on this computer (no API key, no account).

Two open models from Hugging Face, downloaded once (~1 GB) and then run offline:
- an NSFW detector (`nsfw_model`, default Falconsai/nsfw_image_detection): flags explicit pictures;
- CLIP (`clip_model`, default openai/clip-vit-base-patch32), asked which description fits best:
  a drawing, a meme, a game screenshot, an animal, or a photo of a real person / fursuiter / cosplayer,
  or something sexual. Photos of people and sexual-looking pictures are skipped.

Videos and gifs are checked on several frames; one bad frame skips the post. It's stricter than it
needs to be on purpose: when it's unsure, it skips. It writes no captions, so the caption templates
(and `captions.fallback_lines`) are used.

Install once:  pip install -r requirements-local-ai.txt
"""
from __future__ import annotations

import logging
import subprocess
import tempfile
from pathlib import Path

from .models import Post

log = logging.getLogger(__name__)

SAFE = "safe"
LABELS = {
    "a digital drawing, illustration or cartoon": SAFE,
    "a meme or a screenshot with text": SAFE,
    "a video game screenshot": SAFE,
    "a photo of an animal": SAFE,
    "a photo of a real person or a selfie": "real person",
    "a photo of a person in a fursuit, mascot costume or cosplay": "real person",
    "a sexual, nude or explicit image": "sexual",
    "an image of underwear, lingerie or a revealing outfit": "sexual",
}
NSFW_WORDS = ("nsfw", "porn", "hentai", "sexy", "explicit", "nude")


def video_frames(path: str, count: int, tmpdir: str) -> list[str]:
    """`count` frames spread over the clip, as JPEG files."""
    try:
        from .media import probe
        duration = probe(path).get("duration") or 0
    except Exception:
        duration = 0
    times = [duration * (i + 0.5) / count for i in range(count)] if duration > 0 else [0]
    frames = []
    for i, t in enumerate(times):
        out = Path(tmpdir) / f"f{i}.jpg"
        proc = subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-ss", f"{t:.2f}", "-i", path,
                               "-frames:v", "1", "-vf", "scale='min(768,iw)':-2", str(out)], capture_output=True)
        if proc.returncode == 0 and out.exists():
            frames.append(str(out))
    return frames


class LocalScreener:
    """Same interface as ai.Captioner: generate(post, path) -> {"skip": bool, "skip_reason": str} or None."""

    def __init__(self, cfg: dict, nsfw=None, clip=None):
        self.cfg = cfg
        if nsfw is None or clip is None:
            try:
                from transformers import pipeline
            except ImportError as exc:
                raise RuntimeError("local screening needs: pip install -r requirements-local-ai.txt") from exc
            log.info("Loading local screening models (the first time downloads ~1 GB)...")
            nsfw = nsfw or pipeline("image-classification", model=cfg.get("nsfw_model", "Falconsai/nsfw_image_detection"))
            clip = clip or pipeline("zero-shot-image-classification",
                                    model=cfg.get("clip_model", "openai/clip-vit-base-patch32"))
        self.nsfw, self.clip = nsfw, clip

    def check_image(self, path: str) -> str | None:
        """Reason to skip this picture, or None when it looks fine."""
        from PIL import Image

        with Image.open(path) as im:
            im = im.convert("RGB")
            nsfw = sum(r["score"] for r in self.nsfw(im) if any(w in r["label"].lower() for w in NSFW_WORDS))
            if nsfw >= self.cfg.get("nsfw_threshold", 0.3):
                return f"NSFW detector {nsfw:.0%}"
            scores = {r["label"]: r["score"] for r in self.clip(im, candidate_labels=list(LABELS))}
        people = sum(s for lab, s in scores.items() if LABELS.get(lab) == "real person")
        sexual = sum(s for lab, s in scores.items() if LABELS.get(lab) == "sexual")
        if sexual >= self.cfg.get("sexual_threshold", 0.25):
            return f"looks sexual or revealing ({sexual:.0%})"
        if self.cfg.get("block_real_people", True) and people >= self.cfg.get("people_threshold", 0.35):
            return f"looks like a photo of a real person ({people:.0%})"
        return None

    def generate(self, post: Post, path: str | None) -> dict | None:
        if not path or not Path(path).exists():
            return None
        try:
            with tempfile.TemporaryDirectory() as tmp:
                is_still = post.media_type == "image" and not str(path).lower().endswith(".gif")
                frames = [path] if is_still else video_frames(path, int(self.cfg.get("video_frames", 5)), tmp)
                if not frames:
                    return {"skip": True, "skip_reason": "couldn't read the video to check it"}
                for frame in frames:
                    reason = self.check_image(frame)
                    if reason:
                        return {"skip": True, "skip_reason": f"local check: {reason}"}
        except Exception as exc:  # unreadable file etc.: never post what couldn't be checked
            log.warning("Local screening failed for %s: %s", post.id, exc)
            return {"skip": True, "skip_reason": f"couldn't be checked: {str(exc)[:120]}"}
        return {"skip": False, "skip_reason": ""}
