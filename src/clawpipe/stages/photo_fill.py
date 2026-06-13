"""photo-fill clawpipe stage wrapper (spec-181 T023).

ONE clawpipe stage: photo-fill (gap-plan → fill-barrier → C2 tag batch → C3 upload).

Resolves image gaps concurrently through PhotoSource adapters (pexels, aigen)
using the deterministic plan-pass + fill-barrier from
scripts/website/photo_fill.py / photo_fill_barrier.py with state from
photo_fill_state.py (ManifestWriter / FillCache / Budget).

C2 tag, C3 upload, and C4 index are injectable callables on the stage
(`tag_fn` / `upload_fn` / `index_fn`); the defaults are in-process
passthrough/no-op so unit runs never subprocess CLIP or touch R2 — real
wiring is integration scope.

Output contract (successful run):
  {"manifest_path": str, "filled_count": int, "degraded_count": int, "cost_spent": float}

All adapter exceptions translate to SourceUnavailable inside the barrier;
every gap reaches a terminal outcome in {filled, degraded, pruned} per the
fill-plan contract (FR-009/010).
"""
from __future__ import annotations

import json
import logging
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# Repo root relative to this file:
# clawpipe/src/clawpipe/stages/photo_fill.py  →  repo root is 4 parents up
_REPO_ROOT = Path(__file__).resolve().parents[4]
_SCRIPTS_WEBSITE = _REPO_ROOT / "scripts" / "website"


def _import_fill_modules() -> tuple[Any, Any, Any]:
    """Import photo_fill / photo_fill_barrier / photo_fill_state lazily."""
    if str(_SCRIPTS_WEBSITE) not in sys.path:
        sys.path.insert(0, str(_SCRIPTS_WEBSITE))
    import photo_fill  # noqa: PLC0415
    import photo_fill_barrier  # noqa: PLC0415
    import photo_fill_state  # noqa: PLC0415

    return photo_fill, photo_fill_barrier, photo_fill_state


class PhotoFillStage:
    """Clawpipe stage: photo-fill (gap-plan → fill-barrier → C2/C3 chain).

    Args:
        manifest_path: Path to input MediaManifest JSON.
        output_manifest: Path where filled manifest should be written.
        build_phase: "wireframe" or "hifi" (fill only runs in hifi).
        tenant_id: Tenant identifier for config + cache scoping.
        max_concurrency: Max concurrent fill operations per run.
        timeout_per_gap: Per-gap whole-chain timeout in seconds.
        budget_limit: Daily budget in dollars (None = unlimited).
    """

    def __init__(
        self,
        manifest_path: str,
        output_manifest: str,
        build_phase: str = "hifi",
        tenant_id: str | None = None,
        max_concurrency: int = 5,
        timeout_per_gap: int = 30,
        budget_limit: float | None = None,
    ) -> None:
        self.manifest_path = Path(manifest_path)
        self.output_manifest = Path(output_manifest)
        self.build_phase = build_phase
        self.tenant_id = tenant_id or "default"
        self.max_concurrency = max_concurrency
        self.timeout_per_gap = timeout_per_gap
        self.budget_limit = budget_limit
        # Injectable seams (defaults set lazily in run(); unit tests may
        # override any of these — including registry — before calling run()).
        self.registry: Any | None = None
        self.tag_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None
        self.upload_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None
        self.index_fn: Callable[[dict[str, Any]], None] | None = None

    # -- orchestration ---------------------------------------------------------

    def run(self) -> dict[str, Any]:
        """Execute the photo-fill stage; returns the output contract dict."""
        manifest = self._load_manifest()
        if self.build_phase != "hifi":
            # Decision #20: the fill stage is phase-gated; wireframe builds
            # pass the manifest through untouched.
            self._write_passthrough(manifest)
            return self._result(filled=0, degraded=0, cost=0.0, ratio=0.0)

        pf, pfb, pfs = _import_fill_modules()
        # Tenant-real supersede pass (T033): a fresh tenant-real entry shadows
        # any stale auto-fill entry for the same role BEFORE gap detection, so
        # detect_gaps sees superseded roles as covered by the tenant-real
        # asset and the picker never serves the stale auto-fill.
        manifest = pf.supersede_auto_fill(manifest)
        normalized = self._normalize_manifest(manifest)
        required_roles = self._required_roles(manifest, normalized)
        gap_plan = pf.compute_gap_plan(normalized, required_roles)
        registry = self.registry if self.registry is not None else self._build_registry()
        plan = pf.plan_fill(
            gap_plan["gaps"],
            pf.DEFAULT_POLICY,
            registry,
            brand_config=manifest.get("brand") or {},
            manifest=normalized,
            tenant_id=self.tenant_id,
        )

        writer = pfs.ManifestWriter(str(self.output_manifest))
        self._seed_writer(writer, normalized)
        state_dir = self.output_manifest.parent / ".photo-fill-state"
        cache = pfs.FillCache(str(state_dir / "cache"))
        budget = pfs.Budget(
            self._resolve_budget_limit(),
            str(state_dir / f"budget-{self.tenant_id}.json"),
        )

        result = pfb.run_fill_barrier(
            plan,
            writer=writer,
            registry=registry,
            cache=cache,
            budget=budget,
            brand_config=manifest.get("brand") or {},
            tenant_id=self.tenant_id,
            max_concurrency=self.max_concurrency,
            timeout_per_gap=self.timeout_per_gap,
            work_dir=str(state_dir / "work"),
            tag_fn=self.tag_fn,
            upload_fn=self.upload_fn,
            index_fn=self.index_fn,
        )
        self._write_fill_report(pf, result)
        output = self._result(
            filled=result["filled_count"],
            degraded=result["degraded_count"],
            cost=result["cost_spent"],
            ratio=result["degraded_ratio"],
        )
        # Aggregate-degrade gate (T042 / Decision #29): the sentinel makes
        # the trip observable in the printed stage output; the clawpipe CLI
        # exits non-zero on it so the DAG halts before deploy-preview.
        try:
            pf.check_degrade_gate(result)
        except pf.DegradeGateExceeded as exc:
            logger.error("aggregate-degrade gate exceeded: %s", exc)
            output["degrade_gate_exceeded"] = True
        return output

    # -- helpers ---------------------------------------------------------------

    def _resolve_budget_limit(self) -> float:
        """Budget resolution (T027): explicit arg > env PHOTO_FILL_BUDGET_USD.

        Env var is the global daily kill-switch default: 0 ⇒ no paid calls
        (every paid reservation is denied); unset/empty ⇒ unlimited.
        """
        if self.budget_limit is not None:
            return float(self.budget_limit)
        raw = os.environ.get("PHOTO_FILL_BUDGET_USD")
        if raw is None or not raw.strip():
            return float("inf")
        try:
            return float(raw)
        except ValueError as exc:
            raise ValueError(
                f"PHOTO_FILL_BUDGET_USD must be a float, got {raw!r}"
            ) from exc

    def _write_fill_report(self, pf: Any, result: dict[str, Any]) -> None:
        """Write the operator HTML fill report next to the output manifest (T036)."""
        try:
            manifest = json.loads(self.output_manifest.read_text(encoding="utf-8"))
            report = pf.render_fill_report(manifest, result.get("outcomes") or {})
            report_path = self.output_manifest.parent / "fill-report.html"
            report_path.write_text(report, encoding="utf-8")
        except Exception:
            # Operator surface only — never fail the fill run over the report.
            logger.exception("fill-report write failed (non-fatal)")

    def _result(
        self, *, filled: int, degraded: int, cost: float, ratio: float
    ) -> dict[str, Any]:
        return {
            "manifest_path": str(self.output_manifest),
            "filled_count": filled,
            "degraded_count": degraded,
            "cost_spent": cost,
            # Aggregate-degrade ratio (Decision #29; gate wiring = T042).
            "degraded_ratio": ratio,
        }

    def _load_manifest(self) -> dict[str, Any]:
        if not self.manifest_path.exists():
            raise FileNotFoundError(f"manifest not found: {self.manifest_path}")
        data = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError(f"manifest at {self.manifest_path} must be a JSON object")
        return data

    @staticmethod
    def _normalize_manifest(manifest: dict[str, Any]) -> dict[str, Any]:
        """Normalize picker shape ({"images": [...]}) to {"entries": {role: e}}."""
        entries: dict[str, Any] = {}
        raw_entries = manifest.get("entries")
        if isinstance(raw_entries, dict):
            entries.update(raw_entries)
        images = manifest.get("images")
        if isinstance(images, list):
            for entry in images:
                if not isinstance(entry, dict):
                    continue
                provenance = entry.get("provenance") or {}
                if provenance.get("superseded") or entry.get("fillOutcome") == "superseded":
                    continue  # demoted by the tenant-real supersede pass (T033)
                role = entry.get("role")
                if role and (entry.get("cdnPath") or entry.get("assetRef")):
                    entries.setdefault(role, entry)
        return {
            "entries": entries,
            "tombstones": dict(manifest.get("tombstones") or {}),
        }

    @staticmethod
    def _required_roles(
        manifest: dict[str, Any], normalized: dict[str, Any]
    ) -> list[str]:
        """requiredRoles key wins; fallback = declared roles + hero (picker-critical)."""
        declared = manifest.get("requiredRoles")
        if isinstance(declared, list) and declared:
            return [str(r) for r in declared]
        roles = sorted(
            {
                e.get("role")
                for e in (manifest.get("images") or [])
                if isinstance(e, dict) and e.get("role")
            }
            | set(normalized["entries"].keys())
        )
        if "hero" not in roles:
            roles.insert(0, "hero")
        return roles

    @staticmethod
    def _seed_writer(writer: Any, normalized: dict[str, Any]) -> None:
        """Carry existing (tenant-real) entries into the output manifest."""
        for role, entry in normalized["entries"].items():
            if isinstance(entry, dict):
                writer.write_entry(role, entry)

    def _write_passthrough(self, manifest: dict[str, Any]) -> None:
        self.output_manifest.parent.mkdir(parents=True, exist_ok=True)
        self.output_manifest.write_text(
            json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8"
        )

    def _build_registry(self) -> dict[str, Any]:
        """Construct the default adapter registry; missing creds → skip adapter.

        The barrier degrades gaps whose source is absent from the registry,
        so a partially-available registry is safe (FR-010).
        """
        if str(_SCRIPTS_WEBSITE) not in sys.path:
            sys.path.insert(0, str(_SCRIPTS_WEBSITE))
        registry: dict[str, Any] = {}
        try:
            from photo_sources.pexels import (  # noqa: PLC0415
                API_KEY_ENV,
                PexelsAdapter,
                live_enabled,
            )

            # Gated, key-bearing construction. PexelsAdapter requires an api_key;
            # only register when the live gate is up (PHOTO_FILL_PEXELS_ENABLED),
            # otherwise leave pexels absent so gaps degrade (FR-010 / G2 pending).
            if live_enabled():
                registry["pexels"] = PexelsAdapter(
                    api_key=os.environ.get(API_KEY_ENV, "")
                )
        except Exception as exc:
            logger.warning("pexels adapter unavailable: %s", exc)
        try:
            from photo_sources.aigen import AigenAdapter  # noqa: PLC0415

            registry["aigen"] = AigenAdapter()
        except Exception as exc:
            logger.warning("aigen adapter unavailable: %s", exc)
        return registry
