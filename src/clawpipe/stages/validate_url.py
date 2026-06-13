"""validate_url — URL reachability gate stage (spec-169 C8).

Exit codes:
  0 — reachable (HTTP < 400)
  1 — network error / timeout
  2 — HTTP 4xx/5xx
  3 — invalid URL format

Usage (CLI):
  python3 -m clawpipe.stages.validate_url --url <URL>
"""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request
from urllib.parse import urlparse


_TIMEOUT_SECONDS = 10
_ALLOWED_SCHEMES = {"http", "https"}


def validate_url(url: str) -> dict:
    """Validate reachability of *url* via HEAD request.

    Returns a dict with keys: exit_code, url, status_code (int or None).
    """
    if not url:
        return {"exit_code": 3, "url": url, "status_code": None, "error": "empty url"}

    parsed = urlparse(url)
    if parsed.scheme not in _ALLOWED_SCHEMES or not parsed.netloc:
        return {
            "exit_code": 3,
            "url": url,
            "status_code": None,
            "error": f"invalid scheme or missing host: {parsed.scheme!r}",
        }

    req = urllib.request.Request(url, method="HEAD")
    req.add_header("User-Agent", "clawpipe-validate-url/1.0")

    try:
        with urllib.request.urlopen(req, timeout=_TIMEOUT_SECONDS) as resp:
            return {"exit_code": 0, "url": url, "status_code": resp.status}
    except urllib.error.HTTPError as exc:
        return {"exit_code": 2, "url": url, "status_code": exc.code, "error": exc.reason}
    except urllib.error.URLError as exc:
        return {"exit_code": 1, "url": url, "status_code": None, "error": str(exc.reason)}
    except TimeoutError:
        return {"exit_code": 1, "url": url, "status_code": None, "error": "timeout"}


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="Validate URL reachability (spec-169 C8)")
    parser.add_argument("--url", required=True, help="URL to validate")
    args = parser.parse_args()

    result = validate_url(args.url)
    print(json.dumps(result))
    sys.exit(result["exit_code"])


if __name__ == "__main__":
    main()
