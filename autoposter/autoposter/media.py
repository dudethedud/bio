"""ffmpeg-based transforms: vertical 9:16 videos for Shorts/Reels/TikTok, X-safe media for Twitter."""
from __future__ import annotations

import json
import logging
import os
import subprocess
from pathlib import Path

log = logging.getLogger(__name__)

# Per-platform hard limits (seconds) used when trimming.
MAX_SECONDS = {"twitter": 140, "youtube": 180, "instagram": 90, "facebook": 90, "tiktok": 600}
TWITTER_IMAGE_MAX_BYTES = 5 * 1024 * 1024


def probe(path: str) -> dict:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", "-show_format", path],
        check=True, capture_output=True, text=True,
    ).stdout
    data = json.loads(out)
    video = next((s for s in data["streams"] if s["codec_type"] == "video"), {})
    has_audio = any(s["codec_type"] == "audio" for s in data["streams"])
    duration = float(data.get("format", {}).get("duration") or video.get("duration") or 0)
    return {"width": video.get("width"), "height": video.get("height"),
            "duration": duration, "has_audio": has_audio}


def _run(cmd: list[str]) -> None:
    log.debug("ffmpeg: %s", " ".join(cmd))
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg failed: {proc.stderr[-1500:]}")


def vertical_filter(width: int, height: int, background: str) -> str:
    if background == "blur":
        return (
            f"[0:v]split=2[bg][fg];"
            f"[bg]scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},"
            f"boxblur=25:3,eq=brightness=-0.08[bgb];"
            f"[fg]scale={width}:{height}:force_original_aspect_ratio=decrease[fgs];"
            f"[bgb][fgs]overlay=(W-w)/2:(H-h)/2,fps=30,format=yuv420p,setsar=1[v]"
        )
    return (
        f"[0:v]scale={width}:{height}:force_original_aspect_ratio=decrease,"
        f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=black,fps=30,format=yuv420p,setsar=1[v]"
    )


def make_vertical(src: str, dst: str, *, kind: str, width: int = 1080, height: int = 1920,
                  background: str = "blur", max_seconds: float = 90, image_seconds: float = 7) -> str:
    """Render any image/gif/video into a 9:16 H.264/AAC mp4 with an audio track."""
    is_image = kind == "image"
    if is_image:
        inputs = ["-loop", "1", "-t", str(image_seconds), "-i", src]
        has_audio, duration = False, image_seconds
    else:
        info = probe(src)
        inputs = ["-i", src]
        has_audio, duration = info["has_audio"], info["duration"] or max_seconds
    length = min(duration, max_seconds)
    # Some platforms reject or bury silent-stream-less videos, so add silence when needed.
    audio_in = [] if has_audio else ["-f", "lavfi", "-t", str(length), "-i", "anullsrc=r=44100:cl=stereo"]
    audio_map = "0:a:0" if has_audio else "1:a:0"
    cmd = [
        "ffmpeg", "-y", "-hide_banner", *inputs, *audio_in,
        "-filter_complex", vertical_filter(width, height, background),
        "-map", "[v]", "-map", audio_map,
        "-t", f"{length:.2f}",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-profile:v", "high",
        "-c:a", "aac", "-b:a", "128k", "-ar", "44100",
        "-movflags", "+faststart", dst,
    ]
    _run(cmd)
    return dst


def make_twitter_video(src: str, dst: str, max_seconds: float = MAX_SECONDS["twitter"]) -> str:
    """Keep the original aspect ratio but fit within X's limits (H.264/AAC, <=1280px, <=140s)."""
    info = probe(src)
    audio_in = [] if info["has_audio"] else ["-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-shortest"]
    audio_map = "0:a:0" if info["has_audio"] else "1:a:0"
    cmd = [
        "ffmpeg", "-y", "-hide_banner", "-i", src, *audio_in,
        "-vf", "scale='min(1280,iw)':'min(1280,ih)':force_original_aspect_ratio=decrease:force_divisible_by=2,"
               "fps=30,format=yuv420p",
        "-map", "0:v:0", "-map", audio_map,
        "-t", str(max_seconds),
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
        "-c:a", "aac", "-b:a", "128k", "-ar", "44100",
        "-movflags", "+faststart", dst,
    ]
    _run(cmd)
    return dst


def shrink_image(src: str, dst: str) -> str:
    _run(["ffmpeg", "-y", "-hide_banner", "-i", src,
          "-vf", "scale='min(2048,iw)':'min(2048,ih)':force_original_aspect_ratio=decrease", "-q:v", "3", dst])
    return dst


def prepare(platform: str, src: str, kind: str, post_id: str, mcfg: dict) -> tuple[str, str]:
    """Return (path, kind) of the file to upload to `platform`. kind is 'image' or 'video'."""
    out_dir = Path(mcfg["workdir"]) / "out"
    out_dir.mkdir(parents=True, exist_ok=True)
    if platform == "twitter":
        if kind == "image":
            if os.path.getsize(src) <= TWITTER_IMAGE_MAX_BYTES:
                return src, "image"
            return shrink_image(src, str(out_dir / f"{post_id}_twitter.jpg")), "image"
        dst = out_dir / f"{post_id}_twitter.mp4"
        if not dst.exists():
            make_twitter_video(src, str(dst))
        return str(dst), "video"

    # One vertical render is shared by YouTube, Instagram, Facebook and TikTok, so it is trimmed
    # to the strictest of their limits (Instagram's 90s).
    dst = out_dir / f"{post_id}_vertical.mp4"
    if not dst.exists():
        make_vertical(
            src, str(dst), kind=kind, width=mcfg["width"], height=mcfg["height"],
            background=mcfg["background"], image_seconds=mcfg["image_video_seconds"],
            max_seconds=MAX_SECONDS["instagram"],
        )
    return str(dst), "video"
