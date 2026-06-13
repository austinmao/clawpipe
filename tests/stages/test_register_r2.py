"""Tests for the register-r2 stage (spec-179, T020 RED -> T019 GREEN).

Contract: specs/179-photo-ingestion/contracts/stage-register-r2.md
- stamps cdn_url via storage_backend.public_url formula (private -> None)
- single owner of slug (build_slug)
- metadata file shape parseable by the EXISTING photo_gbrain_index reader
- required_keys: metadata_path, registered
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from clawpipe.stages import register_r2
from clawpipe.stages.photo_gbrain_index import _build_page_record

PUBLIC_URL = "https://media.example.com"


def write_tagged(tmp_path: Path, tagged: list[dict]) -> Path:
    p = tmp_path / "tagged.json"
    p.write_text(json.dumps({"tagged": tagged}), encoding="utf-8")
    return p


def write_manifest(tmp_path: Path, items: list[dict]) -> Path:
    p = tmp_path / "batch-input.json"
    p.write_text(json.dumps(items), encoding="utf-8")
    return p


def run_stage(argv: list[str], capsys) -> dict:
    rc = register_r2.main(argv)
    out = capsys.readouterr().out.strip()
    payload = json.loads(out.splitlines()[-1])
    return {"rc": rc, "payload": payload}


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("R2_PHOTOS_PUBLIC_URL", PUBLIC_URL)


TAGGED_PUBLIC = {
    "key": "ceremonia/9f86d081884c-a.heic",
    "filename": "a.heic",
    "caption": "Two women sitting together on a couch, soft daylight",
    "tags": ["women", "indoors", "calm"],
}
ITEM_PUBLIC = {
    "key": "ceremonia/9f86d081884c-a.heic",
    "filename": "a.heic",
    "isPrivate": False,
    "roleHint": "gallery",
    "dimensions": {"w": 4032, "h": 3024},
    "captureDate": "2023-03-06",
}


class TestCdnUrl:
    def test_public_item_gets_formula_url(self, tmp_path, capsys):
        tagged = write_tagged(tmp_path, [TAGGED_PUBLIC])
        manifest = write_manifest(tmp_path, [ITEM_PUBLIC])
        result = run_stage(
            [
                "--tagged", str(tagged),
                "--input", str(manifest),
                "--source-id", "ceremonia",
                "--run-dir", str(tmp_path),
            ],
            capsys,
        )
        assert result["rc"] == 0
        meta = json.loads(Path(result["payload"]["metadata_path"]).read_text())
        record = meta["records"][0]
        assert record["cdn_url"] == f"{PUBLIC_URL}/ceremonia/9f86d081884c-a.heic"

    def test_private_item_cdn_url_none(self, tmp_path, capsys):
        tagged = write_tagged(tmp_path, [TAGGED_PUBLIC])
        manifest = write_manifest(tmp_path, [{**ITEM_PUBLIC, "isPrivate": True}])
        result = run_stage(
            [
                "--tagged", str(tagged),
                "--input", str(manifest),
                "--source-id", "ceremonia",
                "--run-dir", str(tmp_path),
            ],
            capsys,
        )
        meta = json.loads(Path(result["payload"]["metadata_path"]).read_text())
        assert meta["records"][0]["cdn_url"] is None
        assert meta["records"][0]["is_private"] is True


class TestSlugOwnership:
    def test_slug_matches_golden_vectors(self, tmp_path, capsys):
        vectors = json.loads(
            (
                Path(__file__).parents[2]
                / ".."
                / "specs"
                / "179-photo-ingestion"
                / "golden-slug-vectors.json"
            )
            .resolve()
            .read_text(encoding="utf-8")
        )
        sample = vectors[0]
        tagged = write_tagged(
            tmp_path,
            [
                {
                    "key": f"x/9f86d081884c-{sample['filename']}",
                    "filename": sample["filename"],
                    "caption": "c",
                    "tags": ["t"],
                }
            ],
        )
        manifest = write_manifest(
            tmp_path,
            [
                {
                    "key": f"x/9f86d081884c-{sample['filename']}",
                    "filename": sample["filename"],
                    "isPrivate": False,
                }
            ],
        )
        result = run_stage(
            [
                "--tagged", str(tagged),
                "--input", str(manifest),
                "--source-id", sample["source_id"],
                "--run-dir", str(tmp_path),
            ],
            capsys,
        )
        meta = json.loads(Path(result["payload"]["metadata_path"]).read_text())
        assert meta["records"][0]["slug"] == sample["expected_slug"]


class TestGoldenFixtureCompat:
    def test_existing_gbrain_index_reader_parses_output(self, tmp_path, capsys):
        """(d) The UNCHANGED photo_gbrain_index reader must consume our output."""
        tagged = write_tagged(tmp_path, [TAGGED_PUBLIC])
        manifest = write_manifest(tmp_path, [ITEM_PUBLIC])
        result = run_stage(
            [
                "--tagged", str(tagged),
                "--input", str(manifest),
                "--source-id", "ceremonia",
                "--run-dir", str(tmp_path),
            ],
            capsys,
        )
        raw = json.loads(Path(result["payload"]["metadata_path"]).read_text())
        # photo_gbrain_index run(): dict input -> raw.get("records", ...)
        records = raw.get("records")
        assert isinstance(records, list) and records
        page = _build_page_record(records[0], "ceremonia")
        assert page["slug"] == "photo-asset/ceremonia/a"
        assert page["caption"] == TAGGED_PUBLIC["caption"]
        assert page["cdn_url"] == f"{PUBLIC_URL}/ceremonia/9f86d081884c-a.heic"
        assert page["themes"]  # tags threaded into the reader's themes field


class TestIdempotency:
    def test_duplicate_filename_updates_not_duplicates(self, tmp_path, capsys):
        dup = {**TAGGED_PUBLIC, "caption": "updated caption"}
        tagged = write_tagged(tmp_path, [TAGGED_PUBLIC, dup])
        manifest = write_manifest(tmp_path, [ITEM_PUBLIC])
        result = run_stage(
            [
                "--tagged", str(tagged),
                "--input", str(manifest),
                "--source-id", "ceremonia",
                "--run-dir", str(tmp_path),
            ],
            capsys,
        )
        meta = json.loads(Path(result["payload"]["metadata_path"]).read_text())
        assert len(meta["records"]) == 1
        assert meta["records"][0]["caption"] == "updated caption"


class TestContract:
    def test_required_keys(self, tmp_path, capsys):
        tagged = write_tagged(tmp_path, [TAGGED_PUBLIC])
        manifest = write_manifest(tmp_path, [ITEM_PUBLIC])
        result = run_stage(
            [
                "--tagged", str(tagged),
                "--input", str(manifest),
                "--source-id", "ceremonia",
                "--run-dir", str(tmp_path),
            ],
            capsys,
        )
        assert set(result["payload"]) >= {"metadata_path", "registered"}
        assert result["payload"]["registered"] == 1
