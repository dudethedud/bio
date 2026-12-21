"""Free picture screening that runs on this computer (no API key, no account).

Two open models from Hugging Face in ONNX form, downloaded once (~700 MB, into `model_dir`) and then
run offline with ONNX Runtime (no PyTorch, which Windows Smart App Control blocks):
- an NSFW detector (`nsfw_model`, default onnx-community/nsfw_image_detection-ONNX, the Falconsai
  model): flags explicit pictures;
- CLIP (`clip_model`, default Xenova/clip-vit-base-patch32, OpenAI's CLIP), asked which description
  fits best: a drawing, a meme, a game screenshot, an animal, or a photo of a real person / fursuiter /
  cosplayer, or something sexual. Photos of people and sexual-looking pictures are skipped.

Videos and gifs are checked on several frames; one bad frame skips the post. It's stricter than it
needs to be on purpose: when it's unsure, it skips. It writes no captions, so the caption templates
(and `captions.fallback_lines`) are used.

Install once:  pip install -r requirements-local-ai.txt
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import tempfile
import urllib.request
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
HF = "https://huggingface.co"


def fetch_model_file(repo: str, name: str, model_dir: str) -> str:
    """Path of `name` from the Hugging Face repo, downloaded the first time."""
    dest = Path(model_dir) / repo.replace("/", "__") / name
    if dest.exists() and dest.stat().st_size > 0:
        return str(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    log.info("Downloading %s/%s (once)...", repo, name)
    req = urllib.request.Request(f"{HF}/{repo}/resolve/main/{name}", headers={"User-Agent": "autoposter"})
    with urllib.request.urlopen(req, timeout=60) as resp, open(part, "wb") as fh:
        while chunk := resp.read(1 << 20):
            fh.write(chunk)
    os.replace(part, dest)
    return str(dest)


def preprocess(im, pcfg: dict):
    """PIL RGB image -> float32 array [1, 3, H, W], following a Hugging Face preprocessor_config.json."""
    import numpy as np
    from PIL import Image

    size = pcfg.get("size", 224)
    resample = pcfg.get("resample", 3)
    if isinstance(size, int) or "shortest_edge" in size:
        short = size["shortest_edge"] if isinstance(size, dict) else size
        scale = short / min(im.size)
        im = im.resize((max(short, round(im.width * scale)), max(short, round(im.height * scale))), resample)
    elif pcfg.get("do_resize", True):
        im = im.resize((size["width"], size["height"]), resample)
    crop = pcfg.get("crop_size")
    if pcfg.get("do_center_crop") and crop:
        cw, ch = (crop, crop) if isinstance(crop, int) else (crop["width"], crop["height"])
        left, top = (im.width - cw) // 2, (im.height - ch) // 2
        im = im.crop((left, top, left + cw, top + ch))
    arr = np.asarray(im, dtype=np.float32) * pcfg.get("rescale_factor", 1 / 255)
    mean = np.array(pcfg.get("image_mean", [0.5, 0.5, 0.5]), dtype=np.float32)
    std = np.array(pcfg.get("image_std", [0.5, 0.5, 0.5]), dtype=np.float32)
    arr = (arr - mean) / std
    return arr.transpose(2, 0, 1)[None].astype(np.float32)


def _softmax(x):
    import numpy as np
    e = np.exp(x - x.max())
    return e / e.sum()


def _session(path: str):
    import onnxruntime as ort
    return ort.InferenceSession(path, providers=["CPUExecutionProvider"])


class OnnxClassifier:
    """image-classification: im -> [{"label", "score"}]."""

    def __init__(self, repo: str, model_dir: str):
        self.session = _session(fetch_model_file(repo, "onnx/model.onnx", model_dir))
        self.pcfg = json.loads(Path(fetch_model_file(repo, "preprocessor_config.json", model_dir)).read_text("utf-8"))
        id2label = json.loads(Path(fetch_model_file(repo, "config.json", model_dir)).read_text("utf-8"))["id2label"]
        self.labels = [id2label[str(i)] for i in range(len(id2label))]
        self.input = self.session.get_inputs()[0].name

    def __call__(self, im):
        logits = self.session.run(None, {self.input: preprocess(im, self.pcfg)})[0][0]
        return [{"label": lab, "score": float(s)} for lab, s in zip(self.labels, _softmax(logits))]


class OnnxClip:
    """zero-shot-image-classification: (im, candidate_labels) -> [{"label", "score"}]."""

    def __init__(self, repo: str, model_dir: str):
        from tokenizers import Tokenizer

        self.vision = _session(fetch_model_file(repo, "onnx/vision_model.onnx", model_dir))
        self.text = _session(fetch_model_file(repo, "onnx/text_model.onnx", model_dir))
        self.tok = Tokenizer.from_file(fetch_model_file(repo, "tokenizer.json", model_dir))
        self.pcfg = json.loads(Path(fetch_model_file(repo, "preprocessor_config.json", model_dir)).read_text("utf-8"))
        self._text_cache: dict[str, object] = {}

    @staticmethod
    def _output(session, outputs, want: str):
        names = [o.name for o in session.get_outputs()]
        return outputs[names.index(want)] if want in names else outputs[0]

    def _text_embed(self, label: str):
        import numpy as np
        if label not in self._text_cache:
            ids = np.array([self.tok.encode(label).ids[:77]], dtype=np.int64)
            feeds = {}
            for inp in self.text.get_inputs():
                feeds[inp.name] = ids if "ids" in inp.name else np.ones_like(ids)
            emb = self._output(self.text, self.text.run(None, feeds), "text_embeds")[0]
            self._text_cache[label] = emb / np.linalg.norm(emb)
        return self._text_cache[label]

    def __call__(self, im, candidate_labels):
        import numpy as np
        pix = preprocess(im, self.pcfg)
        img = self._output(self.vision, self.vision.run(None, {self.vision.get_inputs()[0].name: pix}), "image_embeds")[0]
        img = img / np.linalg.norm(img)
        logits = np.array([100.0 * float(img @ self._text_embed(lab)) for lab in candidate_labels])
        return [{"label": lab, "score": float(s)} for lab, s in zip(candidate_labels, _softmax(logits))]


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
                import onnxruntime  # noqa: F401
                import tokenizers  # noqa: F401
            except ImportError as exc:
                raise RuntimeError("local screening needs: pip install -r requirements-local-ai.txt") from exc
            model_dir = cfg.get("model_dir", "data/models")
            log.info("Loading local screening models (the first time downloads ~700 MB)...")
            nsfw = nsfw or OnnxClassifier(cfg.get("nsfw_model", "onnx-community/nsfw_image_detection-ONNX"), model_dir)
            clip = clip or OnnxClip(cfg.get("clip_model", "Xenova/clip-vit-base-patch32"), model_dir)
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
