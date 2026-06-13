"""ManifestVisionBackend — Manifest AI vision tagging via OpenAI-compatible endpoint (spec-179).

Public photos:  Cloudflare CDN edge-resized URL (no local bytes).
Private photos: Presigned GET → local resize (Pillow → sips → raw) → base64 data URL.
"""
from __future__ import annotations

import base64
import concurrent.futures
import json
import os
import re
import subprocess
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from clawpipe.backends.tagging_backend import TaggingBackend

_DEFAULT_BASE_URL = "https://app.manifest.build/v1"
_COMPLETIONS_PATH = "/chat/completions"
_TOKEN_ENV = "MANIFEST_PHOTO_VISION_TOKEN"
_BASE_URL_ENV = "MANIFEST_BASE_URL"
_MODEL_ENV = "MANIFEST_VISION_MODEL"
_DEFAULT_MODEL = "auto"
_PUBLIC_ZONE_ENV = "R2_PHOTOS_PUBLIC_URL"
_SMALL_BYTES_THRESHOLD = 1024 * 1024  # 1 MB

_VISION_PROMPT = (
    "Describe this photo for content matching: subject, scene, mood, setting. "
    "At the end of your response include a line formatted exactly as: TAGS: tag1, tag2, tag3, tag4"
)
_REFUSAL_RE = re.compile(
    r"\b(i(?:'m| am) unable|i cannot|i can'?t|i will not|i'm sorry|"
    r"unable to (?:view|process|describe|analyze|see)|"
    r"no (?:image|photo|picture) (?:was |is )?(?:provided|attached|found))\b",
    re.IGNORECASE,
)
_TAGS_LINE_RE = re.compile(r"^TAGS:\s*(.+)$", re.IGNORECASE | re.MULTILINE)


# -- env helpers -------------------------------------------------------------

def _get_token() -> str:
    v = os.environ.get(_TOKEN_ENV, "")
    if not v:
        raise OSError(f"Missing required env var: {_TOKEN_ENV}. Set via Doppler.")
    return v


def _get_public_zone() -> str:
    v = os.environ.get(_PUBLIC_ZONE_ENV, "")
    if not v:
        raise OSError(f"Missing required env var: {_PUBLIC_ZONE_ENV} (e.g. https://media.ceremoniacircle.org).")
    return v.rstrip("/")


# -- tag/caption helpers -----------------------------------------------------

def _extract_tags(caption: str) -> list[str]:
    """Parse TAGS line; fall back to deterministic keyword extraction."""
    m = _TAGS_LINE_RE.search(caption)
    if m:
        return [t.strip().lower() for t in m.group(1).split(",") if t.strip()][:10]
    words = re.findall(r"\b[a-zA-Z]{4,}\b", caption)
    seen: set[str] = set()
    tags: list[str] = []
    for w in words:
        lw = w.lower()
        if lw not in seen:
            seen.add(lw)
            tags.append(lw)
        if len(tags) >= 8:
            break
    return tags if len(tags) >= 4 else tags or ["photo"]


def _clean_caption(caption: str) -> str:
    return _TAGS_LINE_RE.sub("", caption).strip()


# -- private image resize chain ----------------------------------------------

def _fetch_bytes(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "clawpipe/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.read()
    except urllib.error.URLError as exc:
        raise OSError(f"URL fetch failed: {exc.reason}") from exc


def _resize_with_pillow(data: bytes, max_width: int) -> bytes:
    import io  # noqa: PLC0415

    from PIL import Image  # noqa: PLC0415
    img = Image.open(io.BytesIO(data)).convert("RGB")
    w, h = img.size
    if w > max_width:
        img = img.resize((max_width, int(h * max_width / w)), Image.LANCZOS)
    out = io.BytesIO()
    img.save(out, format="JPEG", quality=80, optimize=True)
    return out.getvalue()


def _resize_with_sips(data: bytes, max_width: int) -> bytes:
    with tempfile.TemporaryDirectory() as tmpdir:
        src = Path(tmpdir) / "input.jpg"
        dst = Path(tmpdir) / "output.jpg"
        src.write_bytes(data)
        r = subprocess.run(  # noqa: S603
            ["sips", "--resampleWidth", str(max_width), "--setProperty", "format", "jpeg", str(src), "--out", str(dst)],
            capture_output=True, timeout=30,
        )
        if r.returncode != 0:
            raise OSError(f"sips failed: {r.stderr.decode()}")
        return dst.read_bytes()


def _resize_bytes(data: bytes, max_width: int) -> bytes:
    """Resize: Pillow → sips → passthrough if small (<1 MB)."""
    try:
        return _resize_with_pillow(data, max_width)
    except ImportError:
        pass
    try:
        return _resize_with_sips(data, max_width)
    except (FileNotFoundError, OSError):
        pass
    if len(data) <= _SMALL_BYTES_THRESHOLD:
        return data
    raise OSError("Cannot resize: Pillow not installed and sips unavailable. pip install Pillow.")


def _private_image_data_url(key: str, width: int) -> str:
    from clawpipe.backends.storage_backend import presigned_get_url  # noqa: PLC0415
    presigned = presigned_get_url(key, private=True)
    resized = _resize_bytes(_fetch_bytes(presigned), width)
    return "data:image/jpeg;base64," + base64.b64encode(resized).decode("ascii")


# -- Manifest HTTP call ------------------------------------------------------

def _call_manifest(image_content: dict[str, Any], token: str, base_url: str, model: str, detail: str) -> dict[str, Any]:
    """POST one image to the Manifest chat/completions endpoint. Returns parsed JSON."""
    payload: dict[str, Any] = {
        "model": model,
        "messages": [{"role": "user", "content": [
            {"type": "image_url", "image_url": {**image_content, "detail": detail}},
            {"type": "text", "text": _VISION_PROMPT},
        ]}],
        "max_tokens": 400,
    }
    req = urllib.request.Request(
        base_url + _COMPLETIONS_PATH,
        data=json.dumps(payload).encode(),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read())  # type: ignore[return-value]


# -- per-item processing (never raises) --------------------------------------

def _process_item(item: dict, token: str, base_url: str, model: str, detail: str, width: int) -> dict:
    """Return tagged-dict or failed-dict. Never raises."""
    key: str = item.get("key", "")
    is_private: bool = bool(item.get("isPrivate"))

    # Build image content
    try:
        if is_private:
            image_content: dict[str, Any] = {"url": _private_image_data_url(key, width)}
        else:
            cdn_url = f"{_get_public_zone()}/cdn-cgi/image/width={width},quality=80,format=auto/{key}"
            image_content = {"url": cdn_url}
    except urllib.error.HTTPError as exc:
        return {"key": key, "error": "image_unreachable", "retryable": True, "detail": f"HTTP {exc.code}"}
    except (OSError, ImportError) as exc:
        return {"key": key, "error": "image_unreachable", "retryable": True, "detail": str(exc)}

    # Call Manifest with one in-stage retry for malformed/empty responses
    for attempt in range(2):
        try:
            response = _call_manifest(image_content, token, base_url, model, detail)
        except TimeoutError as exc:
            return {"key": key, "error": "vision_unavailable", "retryable": True, "detail": str(exc)}
        except urllib.error.HTTPError as exc:
            if exc.code == 429 or exc.code >= 500:
                return {"key": key, "error": "vision_unavailable", "retryable": True, "detail": f"HTTP {exc.code}"}
            raise  # 4xx auth — config error, abort run
        except OSError as exc:
            return {"key": key, "error": "image_unreachable", "retryable": True, "detail": str(exc)}

        try:
            choice = response["choices"][0]
            finish_reason: str = choice.get("finish_reason", "")
            content: str = choice["message"]["content"] or ""
        except (KeyError, IndexError, TypeError):
            if attempt == 0:
                continue
            return {"key": key, "error": "vision_malformed", "retryable": True, "detail": "Unparseable response"}

        if finish_reason == "content_filter" or _REFUSAL_RE.search(content):
            return {"key": key, "error": "vision_refused", "retryable": False}

        if not content.strip():
            if attempt == 0:
                continue
            return {"key": key, "error": "vision_malformed", "retryable": True, "detail": "Empty model content"}

        return {
            "key": key,
            "caption": _clean_caption(content),
            "tags": _extract_tags(content),
            "_prompt_tokens": response.get("usage", {}).get("prompt_tokens", 0),
        }

    return {"key": key, "error": "vision_malformed", "retryable": True, "detail": "Max retries exhausted"}


# -- public class ------------------------------------------------------------

class ManifestVisionBackend(TaggingBackend):
    """Vision-tagging backend calling the Manifest AI router.

    Uses ThreadPoolExecutor for bounded concurrency; no asyncio; stdlib + optional Pillow only.

    Env vars (read at call time):
        MANIFEST_PHOTO_VISION_TOKEN  Required.  Bearer token.
        MANIFEST_BASE_URL            Optional.  Default: https://app.manifest.build/v1
        MANIFEST_VISION_MODEL        Optional.  Default: "auto"
        R2_PHOTOS_PUBLIC_URL         Required for public photos.
    """

    def describe(
        self,
        items: list[dict],
        *,
        detail: str = "low",
        width: int = 512,
        concurrency: int = 4,
    ) -> dict:
        """Describe items; returns {"tagged": [...], "failed": [...], "usage": {"prompt_tokens": int}}.

        Raises OSError if MANIFEST_PHOTO_VISION_TOKEN is unset; raises urllib.error.HTTPError on 4xx
        auth failures (both are abort-level, not per-item).
        """
        token = _get_token()
        base_url = os.environ.get(_BASE_URL_ENV, _DEFAULT_BASE_URL).rstrip("/")
        model = os.environ.get(_MODEL_ENV, _DEFAULT_MODEL)

        tagged: list[dict] = []
        failed: list[dict] = []
        prompt_tokens_total = 0

        def _worker(item: dict) -> dict:
            return _process_item(item, token, base_url, model, detail, width)

        with concurrent.futures.ThreadPoolExecutor(max_workers=concurrency) as pool:
            for future in concurrent.futures.as_completed({pool.submit(_worker, it): it for it in items}):
                result = future.result()
                if "error" in result:
                    failed.append({"key": result["key"], "error": result["error"], "retryable": result.get("retryable", True)})
                else:
                    prompt_tokens_total += result.pop("_prompt_tokens", 0)
                    tagged.append(result)

        return {"tagged": tagged, "failed": failed, "usage": {"prompt_tokens": prompt_tokens_total}}
