"""Tests for clawpipe.routing — Pipeline Routing (v0.5.0 US1)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import yaml

from clawpipe.routing import check_health, route_pipeline, score_config


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def config_dir(tmp_path: Path) -> Path:
    """Create a temp directory with sample pipeline YAML configs."""
    d = tmp_path / "configs"
    d.mkdir()

    # email-campaign config
    (d / "email-campaign.yaml").write_text(yaml.dump({
        "pipeline": {
            "name": "email-campaign",
            "version": "1.0",
            "description": "Send email campaign sequence for subscribers",
        },
        "stages": [
            {"name": "write-copy", "command": "echo copy"},
            {"name": "send", "command": "echo send"},
        ],
        "paths": {"base": "/tmp/runs/${pipeline_id}"},
    }))

    # website-builder config
    (d / "website-builder.yaml").write_text(yaml.dump({
        "pipeline": {
            "name": "website-builder",
            "version": "1.0",
            "description": "Build website landing page from design tokens",
        },
        "stages": [
            {"name": "design", "command": "echo design"},
            {"name": "build", "command": "echo build"},
        ],
        "paths": {"base": "/tmp/runs/${pipeline_id}"},
    }))

    return d


@pytest.fixture()
def config_with_health(tmp_path: Path) -> Path:
    """Create a config directory where the top config has a health_check_url."""
    d = tmp_path / "health-configs"
    d.mkdir()

    (d / "email-health.yaml").write_text(yaml.dump({
        "pipeline": {
            "name": "email-campaign-health",
            "version": "1.0",
            "description": "Send email campaign to subscribers",
        },
        "stages": [
            {"name": "send", "command": "echo send", "health_check_url": "http://localhost:9999/health"},
        ],
        "paths": {"base": "/tmp/runs/${pipeline_id}"},
    }))

    (d / "website-fallback.yaml").write_text(yaml.dump({
        "pipeline": {
            "name": "website-email-fallback",
            "version": "1.0",
            "description": "Email subscribers via website pipeline",
        },
        "stages": [
            {"name": "send", "command": "echo send"},
        ],
        "paths": {"base": "/tmp/runs/${pipeline_id}"},
    }))

    return d


# ---------------------------------------------------------------------------
# score_config
# ---------------------------------------------------------------------------


class TestScoreConfig:
    def test_matching_keywords_score_high(self, config_dir: Path) -> None:
        """Config with matching keywords produces a positive score."""
        route = score_config(config_dir / "email-campaign.yaml", "send email campaign")
        assert route.score > 0
        assert len(route.matched_keywords) > 0
        assert route.config_path == str(config_dir / "email-campaign.yaml")

    def test_no_keywords_score_zero(self, config_dir: Path) -> None:
        """Config with zero keyword overlap produces score 0."""
        route = score_config(config_dir / "website-builder.yaml", "xyz qqq rrr")
        assert route.score == 0.0
        assert route.matched_keywords == []

    def test_partial_match(self, config_dir: Path) -> None:
        """Partial keyword overlap produces a score between 0 and 1."""
        route = score_config(config_dir / "email-campaign.yaml", "email something unrelated xyz")
        assert 0 < route.score < 1.0
        assert "email" in route.matched_keywords

    def test_health_status_defaults_unknown(self, config_dir: Path) -> None:
        """Health status defaults to 'unknown' in score_config."""
        route = score_config(config_dir / "email-campaign.yaml", "send email")
        assert route.health_status == "unknown"

    def test_empty_intent(self, config_dir: Path) -> None:
        """Empty intent string produces score 0 (no division by zero)."""
        route = score_config(config_dir / "email-campaign.yaml", "")
        assert route.score == 0.0

    def test_description_words_contribute(self, config_dir: Path) -> None:
        """Words from the config description are included in matching."""
        route = score_config(config_dir / "email-campaign.yaml", "subscribers sequence")
        assert route.score > 0
        assert "subscribers" in route.matched_keywords


# ---------------------------------------------------------------------------
# check_health
# ---------------------------------------------------------------------------


class TestCheckHealth:
    def test_healthy_response(self) -> None:
        """HTTP 200 returns 'healthy'."""
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        with patch("clawpipe.routing._httpx") as mock_httpx:
            mock_httpx.get.return_value = mock_resp
            assert check_health("http://localhost:8080/health") == "healthy"

    def test_unhealthy_response(self) -> None:
        """Non-200 status returns 'unhealthy'."""
        mock_resp = MagicMock()
        mock_resp.status_code = 503
        with patch("clawpipe.routing._httpx") as mock_httpx:
            mock_httpx.get.return_value = mock_resp
            assert check_health("http://localhost:8080/health") == "unhealthy"

    def test_timeout_returns_unknown(self) -> None:
        """Connection timeout returns 'unknown'."""
        with patch("clawpipe.routing._httpx") as mock_httpx:
            mock_httpx.get.side_effect = Exception("connection timed out")
            assert check_health("http://localhost:8080/health") == "unknown"

    def test_no_httpx_returns_unknown(self) -> None:
        """When httpx is None, returns 'unknown'."""
        with patch("clawpipe.routing._httpx", None):
            assert check_health("http://localhost:8080/health") == "unknown"


# ---------------------------------------------------------------------------
# route_pipeline
# ---------------------------------------------------------------------------


class TestRoutePipeline:
    def test_returns_best_match_above_threshold(self, config_dir: Path) -> None:
        """Returns the highest-scoring config when above threshold."""
        result = route_pipeline("send email campaign", config_dir, threshold=0.1)
        assert result is not None, "Expected a match above threshold"
        assert "email-campaign" in result.config_path
        assert result.score > 0.1

    def test_returns_none_below_threshold(self, config_dir: Path) -> None:
        """Returns None when no config exceeds the threshold."""
        result = route_pipeline("xyz qqq rrr bbb ccc", config_dir, threshold=0.9)
        assert result is None

    def test_empty_directory_returns_none(self, tmp_path: Path) -> None:
        """Returns None for an empty config directory."""
        empty_dir = tmp_path / "empty"
        empty_dir.mkdir()
        result = route_pipeline("email campaign", empty_dir)
        assert result is None

    def test_nonexistent_directory_returns_none(self, tmp_path: Path) -> None:
        """Returns None for a directory that does not exist."""
        result = route_pipeline("email", tmp_path / "nonexistent")
        assert result is None

    def test_unhealthy_deprioritized(self, config_with_health: Path) -> None:
        """Unhealthy best-match is deprioritized in favour of runner-up."""
        with patch("clawpipe.routing.check_health", return_value="unhealthy"):
            result = route_pipeline(
                "send email subscribers",
                config_with_health,
                threshold=0.1,
            )
            assert result is not None, "Expected fallback match when primary is unhealthy"
            assert result.score > 0, "Fallback match must have a positive score"
            # Should pick the fallback (runner-up) because top match is unhealthy
            assert "fallback" in result.config_path

    def test_healthy_returns_best(self, config_with_health: Path) -> None:
        """Healthy best-match is returned directly."""
        with patch("clawpipe.routing.check_health", return_value="healthy"):
            result = route_pipeline(
                "send email subscribers",
                config_with_health,
                threshold=0.1,
            )
            assert result is not None, "Expected best match when healthy"
            assert result.score > 0, "Healthy match must have a positive score"
            assert result.config_path.endswith(".yaml"), "Config path must be a YAML file"
            assert result.health_status == "healthy"


# ---------------------------------------------------------------------------
# check_health with respx (real HTTP mock)
# ---------------------------------------------------------------------------


class TestCheckHealthRespx:
    def test_check_health_200_with_respx(self) -> None:
        """Use respx to validate real HTTP request returns 'healthy'."""
        import httpx
        import respx

        with respx.mock:
            respx.get("http://localhost:8080/health").mock(
                return_value=httpx.Response(200)
            )
            result = check_health("http://localhost:8080/health")
        assert result == "healthy"

    def test_check_health_503_with_respx(self) -> None:
        """Use respx to validate real HTTP request returns 'unhealthy' for 503."""
        import httpx
        import respx

        with respx.mock:
            respx.get("http://localhost:9090/health").mock(
                return_value=httpx.Response(503)
            )
            result = check_health("http://localhost:9090/health")
        assert result == "unhealthy"
