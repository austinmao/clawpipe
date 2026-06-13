"""Tests for the vision-tag stage (spec-179, T018 RED -> T017 GREEN).

Contract: specs/179-photo-ingestion/contracts/stage-vision-tag.md
- ONE final JSON dict on stdout with required_keys: tagged, failed, count
- chunked processing with per-chunk checkpoints in <run_dir>/progress.jsonl
- per-item failure isolation (failed[] never aborts the batch)
- --input (batch manifest) XOR --keys (ad-hoc CLI)
- cost pinning: detail="low", width=512 defaults; fake usage <= 3500 tokens
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from clawpipe.backends.tagging_backend import FakeTaggingBackend
from clawpipe.stages import vision_tag


def write_manifest(tmp_path: Path, items: list[dict]) -> Path:
    p = tmp_path / "batch-input.json"
    p.write_text(json.dumps(items), encoding="utf-8")
    return p


def run_stage(argv: list[str], capsys) -> dict:
    rc = vision_tag.main(argv)
    out = capsys.readouterr().out.strip()
    # ONE JSON dict on stdout — the last line is the contract payload
    payload = json.loads(out.splitlines()[-1])
    return {"rc": rc, "payload": payload}


@pytest.fixture()
def run_dir(tmp_path: Path) -> Path:
    d = tmp_path / "run"
    d.mkdir()
    return d


class TestHappyPath:
    def test_three_items_fake_backend(self, tmp_path, run_dir, capsys):
        manifest = write_manifest(
            tmp_path,
            [
                {"key": "ceremonia/9f86d081884c-a.heic", "filename": "a.heic", "isPrivate": False},
                {"key": "ceremonia/aaaaaaaaaaaa-b.heic", "filename": "b.heic", "isPrivate": False},
                {"key": "ceremonia/bbbbbbbbbbbb-c.jpg", "filename": "c.jpg", "isPrivate": False},
            ],
        )
        result = run_stage(
            [
                "--input", str(manifest),
                "--source-id", "ceremonia",
                "--backend", "fake",
                "--run-dir", str(run_dir),
            ],
            capsys,
        )
        assert result["rc"] == 0
        payload = result["payload"]
        assert set(payload) >= {"tagged", "failed", "count"}
        assert payload["count"] == 3
        assert payload["failed"] == []
        keys = {t["key"] for t in payload["tagged"]}
        assert keys == {
            "ceremonia/9f86d081884c-a.heic",
            "ceremonia/aaaaaaaaaaaa-b.heic",
            "ceremonia/bbbbbbbbbbbb-c.jpg",
        }
        for t in payload["tagged"]:
            assert t["caption"]
            assert isinstance(t["tags"], list) and t["tags"]
            assert t["slug"].startswith("photo-asset/ceremonia/")


class TestChunking:
    def test_26_items_two_checkpoints(self, tmp_path, run_dir, capsys):
        items = [
            {
                "key": f"ceremonia/{i:012x}-p{i}.jpg",
                "filename": f"p{i}.jpg",
                "isPrivate": False,
            }
            for i in range(26)
        ]
        manifest = write_manifest(tmp_path, items)
        result = run_stage(
            [
                "--input", str(manifest),
                "--source-id", "ceremonia",
                "--backend", "fake",
                "--chunk-size", "25",
                "--run-dir", str(run_dir),
            ],
            capsys,
        )
        assert result["payload"]["count"] == 26
        progress = (run_dir / "progress.jsonl").read_text(encoding="utf-8").strip().splitlines()
        assert len(progress) == 2
        records = [json.loads(line) for line in progress]
        assert sum(r["tagged"] for r in records) == 26


class TestFailureIsolation:
    def test_refused_item_isolated(self, tmp_path, run_dir, capsys):
        manifest = write_manifest(
            tmp_path,
            [
                {"key": "ceremonia/9f86d081884c-a.heic", "filename": "a.heic", "isPrivate": False},
                {
                    "key": "ceremonia/cccccccccccc-err_refused.heic",
                    "filename": "err_refused.heic",
                    "isPrivate": False,
                },
            ],
        )
        result = run_stage(
            [
                "--input", str(manifest),
                "--source-id", "ceremonia",
                "--backend", "fake",
                "--run-dir", str(run_dir),
            ],
            capsys,
        )
        assert result["rc"] == 0  # batch never aborts on per-item failure
        payload = result["payload"]
        assert payload["count"] == 1
        assert len(payload["failed"]) == 1
        failure = payload["failed"][0]
        assert failure["error"] == "vision_refused"
        assert failure["retryable"] is False

    def test_required_keys_present_when_all_fail(self, tmp_path, run_dir, capsys):
        manifest = write_manifest(
            tmp_path,
            [
                {
                    "key": "ceremonia/cccccccccccc-err_refused.heic",
                    "filename": "err_refused.heic",
                    "isPrivate": False,
                }
            ],
        )
        result = run_stage(
            [
                "--input", str(manifest),
                "--source-id", "ceremonia",
                "--backend", "fake",
                "--run-dir", str(run_dir),
            ],
            capsys,
        )
        payload = result["payload"]
        assert set(payload) >= {"tagged", "failed", "count"}
        assert payload["count"] == 0
        assert payload["tagged"] == []


class TestCliInterface:
    def test_input_and_keys_mutually_exclusive(self, tmp_path, run_dir):
        manifest = write_manifest(tmp_path, [])
        with pytest.raises(SystemExit) as exc:
            vision_tag.main(
                [
                    "--input", str(manifest),
                    "--keys", "ceremonia/9f86d081884c-a.heic",
                    "--source-id", "ceremonia",
                    "--backend", "fake",
                    "--run-dir", str(run_dir),
                ]
            )
        assert exc.value.code not in (0, None)

    def test_keys_adhoc_mode(self, run_dir, capsys):
        result = run_stage(
            [
                "--keys", "ceremonia/9f86d081884c-a.heic",
                "--source-id", "ceremonia",
                "--backend", "fake",
                "--run-dir", str(run_dir),
            ],
            capsys,
        )
        assert result["payload"]["count"] == 1


class TestBackendSeam:
    def test_private_item_and_cost_defaults_reach_backend(
        self, tmp_path, run_dir, capsys, monkeypatch
    ):
        """(f)+(h): stage passes isPrivate through and pins detail/width defaults."""
        calls: list[dict] = []
        real = FakeTaggingBackend()

        class SpyBackend(FakeTaggingBackend):
            def describe(self, items, *, detail="low", width=512, concurrency=4):
                calls.append(
                    {
                        "items": items,
                        "detail": detail,
                        "width": width,
                        "concurrency": concurrency,
                    }
                )
                return real.describe(
                    items, detail=detail, width=width, concurrency=concurrency
                )

        monkeypatch.setattr(vision_tag, "_resolve_backend", lambda name: SpyBackend())

        manifest = write_manifest(
            tmp_path,
            [
                {
                    "key": "ceremonia/9f86d081884c-a.heic",
                    "filename": "a.heic",
                    "isPrivate": True,
                }
            ],
        )
        run_stage(
            [
                "--input", str(manifest),
                "--source-id", "ceremonia",
                "--backend", "fake",
                "--run-dir", str(run_dir),
            ],
            capsys,
        )
        assert calls, "backend.describe was never invoked"
        assert calls[0]["detail"] == "low"
        assert calls[0]["width"] == 512
        assert calls[0]["items"][0]["isPrivate"] is True

    def test_fake_usage_within_cost_bound(self):
        """(h): fake backend reports usage <= 3500 prompt tokens per call."""
        backend = FakeTaggingBackend()
        out = backend.describe([{"key": "x/9f86d081884c-a.heic", "filename": "a.heic"}])
        assert out["usage"]["prompt_tokens"] <= 3500
