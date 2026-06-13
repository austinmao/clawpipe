"""Unit tests for validate_wireframe_output (T007/T009).

Tests cover every contract rule described in spec-172:
  - exactly 1 primary CTA
  - >= 2 non-flat sections
  - scale_contrast >= 4.0
  - every layout_architecture section_name present in funnel_map
"""

from __future__ import annotations

import pytest

from clawpipe.contracts import ContractViolation, validate_wireframe_output


# ---------------------------------------------------------------------------
# Base fixture helpers
# ---------------------------------------------------------------------------

def _make_wireframe(
    *,
    sections: list[dict] | None = None,
    scale_contrast: float = 5.0,
    funnel_map: dict | None = None,
) -> dict:
    """Build a valid wireframe dict; callers override individual fields."""
    if sections is None:
        sections = [
            {
                "section_name": "hero",
                "layout_type": "hero",
                "dominant_element": "headline",
                "cta_weight": "primary",
            },
            {
                "section_name": "features",
                "layout_type": "grid",
                "dominant_element": "cards",
                "cta_weight": "secondary",
            },
            {
                "section_name": "footer",
                "layout_type": "flat",
                "dominant_element": "links",
                "cta_weight": "none",
            },
        ]
    if funnel_map is None:
        funnel_map = {
            s["section_name"]: {
                "funnel_stage": "awareness",
                "objection_resolved": "none",
                "color_application": "brand-primary",
            }
            for s in sections
        }
    return {
        "layout_architecture": sections,
        "scale_contrast": scale_contrast,
        "funnel_map": funnel_map,
    }


# ---------------------------------------------------------------------------
# T007 tests
# ---------------------------------------------------------------------------


def test_one_primary_cta_passes():
    """Exactly one primary CTA + >=2 non-flat + contrast 5 + all mapped → no raise."""
    wf = _make_wireframe()
    validate_wireframe_output(wf)  # must not raise


def test_zero_primary_cta_fails():
    """No sections with cta_weight='primary' → ContractViolation."""
    sections = [
        {
            "section_name": "hero",
            "layout_type": "hero",
            "dominant_element": "headline",
            "cta_weight": "secondary",
        },
        {
            "section_name": "features",
            "layout_type": "grid",
            "dominant_element": "cards",
            "cta_weight": "none",
        },
    ]
    wf = _make_wireframe(sections=sections)
    with pytest.raises(ContractViolation):
        validate_wireframe_output(wf)


def test_two_primary_cta_fails():
    """Two sections with cta_weight='primary' → ContractViolation."""
    sections = [
        {
            "section_name": "hero",
            "layout_type": "hero",
            "dominant_element": "headline",
            "cta_weight": "primary",
        },
        {
            "section_name": "features",
            "layout_type": "grid",
            "dominant_element": "cards",
            "cta_weight": "primary",
        },
    ]
    wf = _make_wireframe(sections=sections)
    with pytest.raises(ContractViolation):
        validate_wireframe_output(wf)


def test_non_flat_sections_min_2():
    """Exactly 2 non-flat sections (plus any flat ones) → no raise."""
    sections = [
        {
            "section_name": "hero",
            "layout_type": "hero",
            "dominant_element": "headline",
            "cta_weight": "primary",
        },
        {
            "section_name": "features",
            "layout_type": "grid",
            "dominant_element": "cards",
            "cta_weight": "secondary",
        },
        {
            "section_name": "footer",
            "layout_type": "flat",
            "dominant_element": "links",
            "cta_weight": "none",
        },
    ]
    wf = _make_wireframe(sections=sections)
    validate_wireframe_output(wf)  # must not raise


def test_all_flat_sections_fails():
    """All sections with layout_type='flat' → ContractViolation."""
    sections = [
        {
            "section_name": "hero",
            "layout_type": "flat",
            "dominant_element": "headline",
            "cta_weight": "primary",
        },
        {
            "section_name": "features",
            "layout_type": "flat",
            "dominant_element": "cards",
            "cta_weight": "none",
        },
    ]
    wf = _make_wireframe(sections=sections)
    with pytest.raises(ContractViolation):
        validate_wireframe_output(wf)


def test_scale_contrast_below_4_fails():
    """scale_contrast=3.5 → ContractViolation."""
    wf = _make_wireframe(scale_contrast=3.5)
    with pytest.raises(ContractViolation):
        validate_wireframe_output(wf)


def test_scale_contrast_at_4_passes():
    """scale_contrast=4.0 (boundary, inclusive) → no raise."""
    wf = _make_wireframe(scale_contrast=4.0)
    validate_wireframe_output(wf)  # must not raise


def test_every_section_mapped_in_funnel_map():
    """All layout_architecture section_names present in funnel_map → no raise."""
    sections = [
        {
            "section_name": "hero",
            "layout_type": "hero",
            "dominant_element": "headline",
            "cta_weight": "primary",
        },
        {
            "section_name": "features",
            "layout_type": "grid",
            "dominant_element": "cards",
            "cta_weight": "none",
        },
    ]
    funnel_map = {
        "hero": {
            "funnel_stage": "awareness",
            "objection_resolved": "none",
            "color_application": "brand-primary",
        },
        "features": {
            "funnel_stage": "consideration",
            "objection_resolved": "value",
            "color_application": "brand-secondary",
        },
    }
    wf = _make_wireframe(sections=sections, funnel_map=funnel_map)
    validate_wireframe_output(wf)  # must not raise


def test_unmapped_section_in_funnel_map_fails():
    """One section_name absent from funnel_map → ContractViolation."""
    sections = [
        {
            "section_name": "hero",
            "layout_type": "hero",
            "dominant_element": "headline",
            "cta_weight": "primary",
        },
        {
            "section_name": "features",
            "layout_type": "grid",
            "dominant_element": "cards",
            "cta_weight": "none",
        },
    ]
    # intentionally omit "features" from funnel_map
    funnel_map = {
        "hero": {
            "funnel_stage": "awareness",
            "objection_resolved": "none",
            "color_application": "brand-primary",
        }
    }
    wf = _make_wireframe(sections=sections, funnel_map=funnel_map)
    with pytest.raises(ContractViolation):
        validate_wireframe_output(wf)
