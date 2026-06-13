"""clawpipe.backends — Storage, tagging, and manifest backends (spec-179-photo-ingestion)."""
from __future__ import annotations

from clawpipe.backends.tagging_backend import FakeTaggingBackend, TaggingBackend


def get_tagging_backend(name: str) -> TaggingBackend:
    """Registry: resolve a tagging backend by name.

    Args:
        name: Backend identifier.  Supported values:
            ``"fake"``     — FakeTaggingBackend (deterministic, no external calls).
            ``"manifest"`` — ManifestVisionBackend (lazy import; requires env creds).

    Returns:
        An instantiated :class:`TaggingBackend`.

    Raises:
        ValueError: For unknown backend names.
    """
    if name == "fake":
        return FakeTaggingBackend()

    if name == "manifest":
        # Lazy import so that ``fake`` works in environments that lack the
        # Manifest SDK / credentials (tests, offline dev, CI without secrets).
        from clawpipe.backends.manifest_vision_backend import ManifestVisionBackend  # noqa: PLC0415
        return ManifestVisionBackend()

    raise ValueError(f"Unknown tagging backend: {name!r}. Valid options: 'fake', 'manifest'.")


__all__ = [
    "FakeTaggingBackend",
    "TaggingBackend",
    "get_tagging_backend",
]
