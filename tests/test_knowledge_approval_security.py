from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from clawpipe.approval import (
    KnowledgeApprovalTokenError,
    create_knowledge_approval_token,
    validate_knowledge_approval_token,
)
from clawpipe.runner import PipelineRunner


SECRET = "test-secret"
NOW = datetime(2026, 6, 7, 10, 0, tzinfo=timezone.utc)
BUNDLE_DIGEST = "sha256:" + "a" * 64


def _token(**overrides: object) -> str:
    payload = {
        "secret": SECRET,
        "tenant_id": "ceremonia",
        "run_id": "run_001",
        "stage": "knowledge-approval",
        "bundle_digest": BUNDLE_DIGEST,
        "allowed_options": ["approve", "approve_partial", "revise", "hold", "reject"],
        "role": "tenant-knowledge-approver",
        "ttl_seconds": 300,
        "now": NOW,
    }
    payload.update(overrides)
    return create_knowledge_approval_token(**payload)


def _validate(token: str, **overrides: object) -> dict:
    payload = {
        "token": token,
        "secret": SECRET,
        "tenant_id": "ceremonia",
        "run_id": "run_001",
        "stage": "knowledge-approval",
        "bundle_digest": BUNDLE_DIGEST,
        "option": "approve",
        "role": "tenant-knowledge-approver",
        "now": NOW + timedelta(seconds=30),
    }
    payload.update(overrides)
    return validate_knowledge_approval_token(**payload)


def test_signed_token_validates_when_context_matches() -> None:
    result = _validate(_token())

    assert result["tenant_id"] == "ceremonia"
    assert result["bundle_digest"] == BUNDLE_DIGEST


def test_token_ttl_is_enforced() -> None:
    with pytest.raises(KnowledgeApprovalTokenError, match="expired"):
        _validate(_token(), now=NOW + timedelta(seconds=301))


def test_token_is_single_use_when_used_token_set_is_supplied() -> None:
    used_tokens: set[str] = set()
    token = _token()

    _validate(token, used_tokens=used_tokens)
    with pytest.raises(KnowledgeApprovalTokenError, match="already used"):
        _validate(token, used_tokens=used_tokens)


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("tenant_id", "other", "tenant"),
        ("run_id", "run_002", "run"),
        ("stage", "other-approval", "stage"),
        ("bundle_digest", "sha256:" + "b" * 64, "bundle"),
        ("role", "viewer", "role"),
    ],
)
def test_context_binding_is_enforced(field: str, value: str, message: str) -> None:
    with pytest.raises(KnowledgeApprovalTokenError, match=message):
        _validate(_token(), **{field: value})


def test_invalid_option_is_rejected() -> None:
    with pytest.raises(KnowledgeApprovalTokenError, match="option"):
        _validate(_token(), option="ship_it")


def test_approve_partial_requires_valid_selection_manifest() -> None:
    token = _token()

    with pytest.raises(KnowledgeApprovalTokenError, match="selection manifest"):
        _validate(token, option="approve_partial", selection_manifest=None)

    with pytest.raises(KnowledgeApprovalTokenError, match="bundle_digest"):
        _validate(
            token,
            option="approve_partial",
            selection_manifest={
                "bundle_digest": "sha256:" + "b" * 64,
                "approved_ids": ["prop_001"],
                "rejected_ids": [],
                "held_ids": [],
                "operator_id": "operator_001",
                "approved_at": "2026-06-07T10:01:00Z",
            },
        )

    result = _validate(
        token,
        option="approve_partial",
        selection_manifest={
            "bundle_digest": BUNDLE_DIGEST,
            "approved_ids": ["prop_001"],
            "rejected_ids": [],
            "held_ids": [],
            "operator_id": "operator_001",
            "approved_at": "2026-06-07T10:01:00Z",
        },
    )
    assert result["option"] == "approve_partial"


def test_runner_enforces_signed_knowledge_approval_token(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("CLAWPIPE_KNOWLEDGE_APPROVAL_SECRET", SECRET)
    config = tmp_path / "knowledge-pipeline.yaml"
    config.write_text(
        """
pipeline:
  name: knowledge-token-runner
  version: "1.0"
paths:
  base: "{base}/${{pipeline_id}}"
  artifacts: "${{base}}/artifacts"
stages:
  - name: validate-final-proposals
    type: command
    command: python -c "import json; print(json.dumps({{'bundle_digest':'{bundle_digest}'}}))"
  - name: approval
    type: approval
    depends_on: [validate-final-proposals]
    knowledge_approval:
      bundle_digest_path: validate-final-proposals.output.bundle_digest
      role: tenant-knowledge-approver
      ttl_seconds: 300
    approval_options:
      - value: approve
        label: Approve
      - value: approve_partial
        label: Approve selected
        metadata_schema:
          $ref: schemas/approval-selection-manifest.schema.json
      - value: reject
        label: Reject
  - name: publish
    type: command
    command: python -c 'print("published")'
    depends_on: [approval]
    condition: $approval.approval.value == approve
""".format(
            base=tmp_path / "runs",
            bundle_digest=BUNDLE_DIGEST,
        )
    )
    runner = PipelineRunner(str(config))

    pause = runner.run(
        pipeline_id="run_001",
        args={"tenant_id": "ceremonia"},
    )

    assert pause.status == "needs_approval"
    assert pause.resumeToken.startswith("ey")

    bad = runner.resume(
        "run_001",
        option_value="approve",
        metadata={"knowledge_approval_token": "bad.token"},
    )
    assert bad.status == "failed"
    assert "approval token" in bad.error

    ok = runner.resume(
        "run_001",
        option_value="approve",
        metadata={"knowledge_approval_token": pause.resumeToken},
    )
    assert ok.status == "ok"
