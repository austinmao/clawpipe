"""Backend: storage_backend — Storage URL helpers (spec-179-photo-ingestion).

Provides two functions for deriving URLs for R2-hosted objects:

  public_url(key)                  — permanent public CDN URL
  presigned_get_url(key, ttl, ...)  — short-lived authenticated GET URL (boto3)

Design notes
------------
* Dependency-free at import time: boto3 is imported lazily inside
  ``presigned_get_url`` so that stages that only need ``public_url`` do not
  require boto3 in their environment.
* All required env vars are read at call time (not at import time) so that
  the module can be imported in test environments without a full env set up.

Environment variables
---------------------
R2_PHOTOS_PUBLIC_URL         Base URL for the public R2 bucket
                             (e.g. https://media.ceremoniacircle.org)
R2_PHOTOS_ENDPOINT           S3-compatible endpoint for presigned ops
                             (e.g. https://<account>.r2.cloudflarestorage.com)
R2_PHOTOS_ACCESS_KEY_ID      R2 access key ID
R2_PHOTOS_SECRET_ACCESS_KEY  R2 secret access key
R2_PHOTOS_PRIVATE_BUCKET     Bucket name for private objects
R2_PHOTOS_PUBLIC_BUCKET      Bucket name for public objects
"""
from __future__ import annotations

import os

# ---------------------------------------------------------------------------
# Public URL (no external dependency)
# ---------------------------------------------------------------------------

_PUBLIC_URL_ENV = "R2_PHOTOS_PUBLIC_URL"


def public_url(key: str) -> str:
    """Return the permanent public CDN URL for *key*.

    Formula: ``R2_PHOTOS_PUBLIC_URL.rstrip('/') + '/' + key``

    Args:
        key: The R2 object key (e.g. ``ceremonia/9f86d081884c-photo.heic``).

    Returns:
        A fully-qualified public URL string.

    Raises:
        EnvironmentError: If ``R2_PHOTOS_PUBLIC_URL`` is not set.
    """
    base = os.environ.get(_PUBLIC_URL_ENV)
    if not base:
        raise OSError(
            f"Missing required environment variable: {_PUBLIC_URL_ENV}. "
            "Set it to the public base URL of the R2 bucket "
            "(e.g. https://media.ceremoniacircle.org)."
        )
    return base.rstrip("/") + "/" + key


# ---------------------------------------------------------------------------
# Presigned GET URL (boto3 — lazy import)
# ---------------------------------------------------------------------------

_PRESIGN_REQUIRED_ENV = (
    "R2_PHOTOS_ENDPOINT",
    "R2_PHOTOS_ACCESS_KEY_ID",
    "R2_PHOTOS_SECRET_ACCESS_KEY",
)
_PRIVATE_BUCKET_ENV = "R2_PHOTOS_PRIVATE_BUCKET"
_PUBLIC_BUCKET_ENV = "R2_PHOTOS_PUBLIC_BUCKET"


def presigned_get_url(
    key: str,
    ttl: int = 900,
    private: bool = True,
) -> str:
    """Return a short-lived presigned GET URL for *key*.

    boto3 is imported lazily so that environments without it can still use
    ``public_url`` without an ``ImportError``.

    Args:
        key:     The R2 object key.
        ttl:     Expiry in seconds (default 900 = 15 minutes).
        private: When ``True`` (default), use the private bucket
                 (``R2_PHOTOS_PRIVATE_BUCKET``); otherwise use the public
                 bucket (``R2_PHOTOS_PUBLIC_BUCKET``).

    Returns:
        A presigned URL string valid for *ttl* seconds.

    Raises:
        ImportError:      If boto3 is not installed.
        EnvironmentError: If any required env var is missing.
    """
    # Lazy boto3 import — must happen before env validation so the error
    # message is accurate (missing dep vs missing env var).
    try:
        import boto3  # noqa: PLC0415
    except ImportError as exc:
        raise ImportError(
            "boto3 is required for presigned_get_url but is not installed. "
            "Install it with: pip install boto3"
        ) from exc

    # Validate required env vars.
    bucket_env = _PRIVATE_BUCKET_ENV if private else _PUBLIC_BUCKET_ENV
    required = list(_PRESIGN_REQUIRED_ENV) + [bucket_env]
    missing = [k for k in required if not os.environ.get(k)]
    if missing:
        raise OSError(
            f"Missing required environment variable(s): {', '.join(missing)}"
        )

    endpoint = os.environ[_PRESIGN_REQUIRED_ENV[0]]
    access_key = os.environ[_PRESIGN_REQUIRED_ENV[1]]
    secret_key = os.environ[_PRESIGN_REQUIRED_ENV[2]]
    bucket = os.environ[bucket_env]

    client = boto3.client(
        "s3",
        endpoint_url=endpoint,
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key,
        region_name="auto",
    )
    return client.generate_presigned_url(
        "get_object",
        Params={"Bucket": bucket, "Key": key},
        ExpiresIn=ttl,
    )
