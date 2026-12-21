from __future__ import annotations

import time

import requests

from ..models import Post, PublishResult


class PublishError(RuntimeError):
    pass


class Publisher:
    name: str = "base"
    #: media kinds this platform accepts directly ('image', 'video')
    accepts: tuple[str, ...] = ("video",)

    def publish(self, path: str, kind: str, text: dict, post: Post) -> PublishResult:  # pragma: no cover
        raise NotImplementedError


def check(resp: requests.Response, what: str) -> dict:
    if resp.status_code >= 400:
        raise PublishError(f"{what} failed: HTTP {resp.status_code} {resp.text[:800]}")
    try:
        return resp.json() if resp.content else {}
    except ValueError:
        return {}


def poll(fn, *, timeout: float = 600, interval: float = 5):
    """Call fn() until it returns a truthy value or timeout expires."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        result = fn()
        if result:
            return result
        time.sleep(interval)
    raise PublishError("timed out waiting for media processing")
