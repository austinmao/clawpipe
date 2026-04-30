# ClawPipe Test Quality Report v0.5.0

Generated: 2026-03-25

## Summary

- **Total test files**: 39
- **Total tests**: ~520
- **Total mock references** (patch/MagicMock/Mock): ~185
- **Files with issues**: 18
- **Critical issues**: 4
- **High issues**: 8
- **Medium issues**: 14
- **Low issues**: 7

---

## Per-File Analysis

### tests/test_adversarial.py
- **Test count**: 15
- **Mock count**: 8 (patch: 4, MagicMock: 4)
- **Issues**:
  - **[High] Test pollution — os.environ manipulation without cleanup** (lines 242-257): `test_adversarial_model_env_override` directly calls `os.environ.pop("CLAWPIPE_MODEL", None)` and restores in a try/finally, but if the test raises between pop and finally, env state leaks. Should use `monkeypatch.delenv` instead.
  - **[Medium] Ambiguous status assertion** (line 622 in runner, but pattern appears here at line 179): `assert outcome.passed is True` after mocking the entire reflection loop — only verifies the mock returns what was set up, not real behavior.
- **Severity**: High

### tests/test_approval.py
- **Test count**: 22
- **Mock count**: 1 (patch: 1)
- **Issues**:
  - None significant. Well-structured integration tests using `tmp_path` and real `PipelineRunner`. Good mix of unit and integration.
- **Severity**: Low (clean)

### tests/test_audit.py
- **Test count**: 10
- **Mock count**: 0
- **Issues**:
  - None. Pure integration tests against real YAML I/O. Excellent quality.
- **Severity**: Low (clean)

### tests/test_cli.py
- **Test count**: 32
- **Mock count**: 3 (monkeypatch: 3)
- **Issues**:
  - **[Low] Weak assertion** (line 203): `assert envelope["status"] in ("ok", "needs_approval", "failed", "cancelled")` — accepts any of four statuses, making the assertion vacuous. Should assert a specific expected status.
- **Severity**: Low

### tests/test_config.py
- **Test count**: 18
- **Mock count**: 0
- **Issues**:
  - None. Clean file-based integration tests.
- **Severity**: Low (clean)

### tests/test_contracts.py
- **Test count**: 12
- **Mock count**: 0
- **Issues**:
  - **[Medium] Conditional assertion** (lines 228-234): `if hasattr(violation, "violations"): assert len(violation.violations) == 2` — the assertion is skipped if the attribute does not exist, silently passing even if the implementation is incomplete.
- **Severity**: Medium

### tests/test__contracts_minimal.py
- **Test count**: 12
- **Mock count**: 0
- **Issues**:
  - **[Medium] Same conditional assertion as test_contracts.py** (lines 226-229): `if hasattr(violation, "violations"): assert len(violation.violations) == 2` — identical skip-if-missing pattern.
- **Severity**: Medium

### tests/test__state_minimal.py
- **Test count**: 10
- **Mock count**: 0 (monkeypatch used correctly via fixture)
- **Issues**:
  - **[Low] Unused import** (line 5): `import time` at module level is never used (only re-imported inside worker function).
- **Severity**: Low

### tests/test_dag.py
- **Test count**: 9
- **Mock count**: 0
- **Issues**:
  - None. Clean unit tests with real model objects.
- **Severity**: Low (clean)

### tests/test_event_log.py
- **Test count**: 24
- **Mock count**: 0
- **Issues**:
  - None. Excellent JSONL I/O integration tests with `tmp_path`.
- **Severity**: Low (clean)

### tests/test_exploration.py
- **Test count**: 16
- **Mock count**: 0
- **Issues**:
  - None. Clean unit tests.
- **Severity**: Low (clean)

### tests/test_factory.py
- **Test count**: 29
- **Mock count**: 2 (patch.dict: 2)
- **Issues**:
  - None significant. Uses real subprocess for `refine_with_llm` tests.
- **Severity**: Low (clean)

### tests/test_goals.py
- **Test count**: 24
- **Mock count**: 0 (uses respx for HTTP mocking — correct approach)
- **Issues**:
  - None. Well-structured with `respx.mock` for HTTP tests.
- **Severity**: Low (clean)

### tests/test_guardrails.py
- **Test count**: 13
- **Mock count**: 0
- **Issues**:
  - None. Clean unit tests with fixture-based guardrail objects.
- **Severity**: Low (clean)

### tests/test_lessons.py
- **Test count**: 21
- **Mock count**: 5 (patch: 3, MagicMock: 2)
- **Issues**:
  - **[Critical] Test pollution — os.environ modified without monkeypatch** (lines 230-231, 253-254, 325, 479-481): `prime_lessons` sets `os.environ["CLAWPIPE_PRIOR_FAILURES"]` and `os.environ["CLAWPIPE_MEM0_CONTEXT"]` as side effects. Tests use `monkeypatch.delenv` to clear BEFORE the call, but after the call the env vars persist into subsequent tests if pytest ordering changes. The `monkeypatch.delenv` at test start is a cleanup-before pattern, not cleanup-after. If tests run in different order, pollution occurs.
  - **[Medium] Weak assertion** (line 297): `assert mock_mem0_client.add.call_count <= 5` and `assert mock_mem0_client.add.call_count >= 1` — range assertion (1-5) is imprecise. Should assert exact expected count.
- **Severity**: Critical

### tests/test_mcp_server.py
- **Test count**: 10
- **Mock count**: 10 (MagicMock: 7, patch: 3)
- **Issues**:
  - **[High] Over-mocking — mock count exceeds test count**: 10 mock refs for 10 tests. Every test mocks `FastMCP` class and server instance. No test exercises real FastMCP behavior.
  - **[Medium] Missing integration tests**: The file has a single `test_server_creates_with_real_fastmcp` that `pytest.skip`s if FastMCP is not installed, meaning CI never exercises real MCP.
  - **[Medium] Weak delegation verification** (lines 186-200): `test_run_tool_delegates_to_cmd_run` only asserts `callable(tools["run"])` — never actually calls the tool to verify delegation.
- **Severity**: High

### tests/test_model_router.py
- **Test count**: 21
- **Mock count**: 0
- **Issues**:
  - None. Excellent pure-function unit tests with `pytest.approx`.
- **Severity**: Low (clean)

### tests/test_models.py
- **Test count**: 9
- **Mock count**: 0
- **Issues**:
  - None. Clean Pydantic model validation tests.
- **Severity**: Low (clean)

### tests/test_priority.py
- **Test count**: 12
- **Mock count**: 0
- **Issues**:
  - None. Clean unit tests for scoring and queue behavior.
- **Severity**: Low (clean)

### tests/test_protocol.py
- **Test count**: 18
- **Mock count**: 0
- **Issues**:
  - None. Clean unit and integration tests for MessageBus and agent_card.
- **Severity**: Low (clean)

### tests/test_quality.py
- **Test count**: 14
- **Mock count**: 0
- **Issues**:
  - None. Clean quality scoring tests with proper `monkeypatch.delenv` in autouse fixture.
- **Severity**: Low (clean)

### tests/test_reasoning.py
- **Test count**: 8
- **Mock count**: 4 (patch: 4)
- **Issues**:
  - **[Medium] All ReAct loop tests use mocked execute_stage**: No test exercises a real subprocess through the reasoning loop. The `generate_thought` and `evaluate_observation` tests are clean unit tests, but `run_react_loop` tests are 100% mocked.
- **Severity**: Medium

### tests/test_reflection.py
- **Test count**: 8
- **Mock count**: 2 (patch: 1, MagicMock: 0, but `mock_critic` lambdas: 5)
- **Issues**:
  - **[Medium] Mixed mock/real in same class**: `TestReflectionFeedbackInjection` has `test_feedback_env_var_set_on_retry` (fully mocked with `patch("clawpipe.reflection.execute_stage")`) and `test_feedback_env_var_real_script` (real subprocess). The mocked test at line 196-217 verifies mock call counts rather than real behavior.
- **Severity**: Medium

### tests/test_retry.py
- **Test count**: 21
- **Mock count**: 0
- **Issues**:
  - **[Low] Defensive try/except for optional feature** (lines 194-205): `test_max_retries_zero` wraps a `retry_allowed` import in try/except ImportError, re-raising it. This is a TDD artifact that should be cleaned up now that the feature is implemented.
- **Severity**: Low

### tests/test_routing.py
- **Test count**: 14
- **Mock count**: 5 (patch: 4, MagicMock: 1)
- **Issues**:
  - None significant. Good mix of mock-based `check_health` tests and respx-based real HTTP tests.
- **Severity**: Low (clean)

### tests/test_rubric.py
- **Test count**: 16
- **Mock count**: 0
- **Issues**:
  - None. Excellent unit tests for rubric loading and evaluation.
- **Severity**: Low (clean)

### tests/test_rubric_gen.py
- **Test count**: 14
- **Mock count**: 0
- **Issues**:
  - None. Clean unit tests for auto-rubric generation.
- **Severity**: Low (clean)

### tests/test_runner.py
- **Test count**: ~35
- **Mock count**: 3 (patch: 2, MagicMock: 1)
- **Issues**:
  - **[Critical] Test pollution — global file side effect** (line 339): `Path("/tmp/clawpipe-test-attempt-counter").unlink(missing_ok=True)` modifies a shared global path outside `tmp_path`. If two test runs happen concurrently (CI parallelism), they interfere with each other.
  - **[High] Weak assertion** (line 622): `assert envelope.status in ("failed", "ok")` — accepts either status, making the assertion meaningless. This is documented as "TDD red phase" but has not been tightened.
  - **[Medium] Shared fixture path**: The `FIXTURES` constant at line 23 uses `Path(__file__).parent / "fixtures"` which is fine, but tests at line 61 hardcode `f"bash {FIXTURES}/scripts/stage-pass.sh"` — if the test is ever run from a different working directory, paths break.
- **Severity**: Critical

### tests/test_state.py
- **Test count**: 13
- **Mock count**: 0
- **Issues**:
  - None. Clean state machine transition tests.
- **Severity**: Low (clean)

### tests/test_triggers.py
- **Test count**: 16
- **Mock count**: 3 (patch: 3)
- **Issues**:
  - **[High] Fragile datetime mocking** (lines 182-213): `patch("clawpipe.triggers.datetime")` with `mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)` is brittle. If the implementation accesses any datetime attribute other than `.now()`, the mock silently returns a MagicMock instead of raising. Should use `freezegun` or `time-machine` for reliable time mocking.
- **Severity**: High

### tests/test_validation.py
- **Test count**: 10
- **Mock count**: 0
- **Issues**:
  - **[Medium] Weak assertion** (line 184): `assert result is None or result` — accepts either None or any truthy value. Should assert a specific expected return type.
- **Severity**: Medium

### tests/test_watchdog.py
- **Test count**: 7
- **Mock count**: 2 (patch: 1, MagicMock: 1)
- **Issues**:
  - **[High] Auto-recover test only verifies mock was called** (lines 224-229): `test_auto_resume_flow` patches `resume_pipeline` and asserts `mock_resume.assert_called_once()` then `assert "run-stalled" in str(call_kwargs)`. This verifies the mock was called, not that recovery actually works. No integration test exercises real recovery.
- **Severity**: High

### tests/integrations/test_beads.py
- **Test count**: 11
- **Mock count**: 7 (patch: 5, MagicMock: 2)
- **Issues**:
  - **[High] Over-mocking in unit section**: 7 mock references for 6 pure-mock tests. However, the file redeems itself with 3 real-script integration tests (`TestBeadsRealScriptReady`, `TestBeadsPrimeRealScript`) that exercise actual subprocess.run with tmp_path scripts.
  - **[Medium] Test pollution in real-script tests** (line 145): `monkeypatch.setenv("PATH", ...)` modifies PATH, but `monkeypatch` handles cleanup automatically. This is acceptable.
- **Severity**: Medium (net: acceptable due to real-script tests)

### tests/integrations/test_clawwrap.py
- **Test count**: 5
- **Mock count**: 6 (patch: 5, MagicMock: 1)
- **Issues**:
  - **[Critical] Over-mocking — 100% mocked, zero integration tests**: Every test patches `clawpipe.integrations.clawwrap.httpx`. No test exercises a real HTTP call (not even via `respx`). The outbound gate is a critical security boundary. Mock-only coverage provides false confidence.
  - **[High] Missing integration test**: No respx-based test to validate actual request construction (URL, JSON body, headers). Compare with `test_mem0.py` which has both mock and respx tests.
- **Severity**: Critical

### tests/integrations/test_mem0.py
- **Test count**: 11
- **Mock count**: 8 (patch: 6, MagicMock: 2)
- **Issues**:
  - Good structure: mock-based unit tests PLUS respx-based integration tests (`TestAddLessonRespx`, `TestSearchLessonsRespx`). The respx tests validate actual request body construction.
  - **[Low] Mock count slightly high** but justified by the dual-test approach.
- **Severity**: Low (clean)

### tests/integrations/test_opik.py
- **Test count**: 10
- **Mock count**: 12 (MagicMock: 9, patch: 3)
- **Issues**:
  - **[High] Over-mocking — mock count (12) exceeds test count (10)**: Every test mocks the entire opik module hierarchy (module -> Opik class -> client -> trace/span). No test exercises real Opik behavior.
  - **[Medium] Weak assertion pattern** (line 34): `assert "pipe-001/build" in call_kwargs.kwargs.get("name", call_kwargs.args[0] if call_kwargs.args else "")` — overly defensive, checking kwargs OR args. If the API changes to positional, the test silently adapts instead of failing.
- **Severity**: High

### tests/integrations/test_paperclip.py
- **Test count**: 8
- **Mock count**: 8 (patch: 6, MagicMock: 2)
- **Issues**:
  - **[High] Over-mocking — 100% mocked, zero integration tests**: Same pattern as test_clawwrap.py. Every test patches httpx entirely. No respx-based test validates request construction.
  - **[Medium] Weak assertion** (line 28): `assert result is not None` without checking the actual structure matches expectations.
- **Severity**: High

### tests/integrations/test_rag.py
- **Test count**: 18
- **Mock count**: 6 (patch: 6)
- **Issues**:
  - Good mix: `retrieve_from_lessons` tests use real `tmp_path` + JSONL files. `retrieve_from_mem0` tests mock `search_lessons`.
  - No issues.
- **Severity**: Low (clean)

### tests/plugin/test_gateway.py
- **Test count**: 21
- **Mock count**: 18 (patch: 14, MagicMock: 4)
- **Issues**:
  - **[High] Over-mocking — mock count (18) nearly matches test count (21)**: Every test mocks `PipelineRunner`. The gateway plugin is never tested with a real runner against a real pipeline config.
  - **[Medium] Missing integration test**: No test exercises `handle_tool_call` -> real PipelineRunner -> real pipeline execution -> real Envelope. All Envelopes are MagicMock objects with `.model_dump()` returning hardcoded dicts.
- **Severity**: High

### tests/conftest.py
- **Fixture count**: 7
- **Mock count**: 3 (patch: 3, MagicMock: 3)
- **Issues**:
  - **[Medium] Unused fixtures**: `mock_paperclip`, `mock_opik`, and `mock_agent_squad` are defined as session/function fixtures but are only used in `test_runner.py` (mock_opik) and nowhere else for the other two. Grep shows `mock_paperclip` is never referenced by any test. `mock_agent_squad` is also unreferenced.
- **Severity**: Medium

---

## Issue Summary Table

| # | File | Issue | Severity | Line(s) |
|---|------|-------|----------|---------|
| 1 | test_runner.py | Global file path `/tmp/clawpipe-test-attempt-counter` outside tmp_path | Critical | 339 |
| 2 | test_lessons.py | os.environ set by prime_lessons persists across tests | Critical | 230-231, 325, 479-481 |
| 3 | integrations/test_clawwrap.py | 100% mocked, zero integration tests for security-critical outbound gate | Critical | all |
| 4 | test_contracts.py + test__contracts_minimal.py | Conditional `if hasattr` skips assertion silently | Critical | 228-229, 226-229 |
| 5 | test_mcp_server.py | Over-mocking (10 mocks / 10 tests), tool delegation never verified | High | 186-200 |
| 6 | test_watchdog.py | Auto-recover test only checks mock was called, no real recovery test | High | 224-229 |
| 7 | test_triggers.py | Fragile datetime patching, should use freezegun or time-machine | High | 182-213 |
| 8 | test_runner.py | Weak assertion `status in ("failed", "ok")` | High | 622 |
| 9 | integrations/test_opik.py | Over-mocking (12 mocks / 10 tests), no real Opik test | High | all |
| 10 | integrations/test_paperclip.py | Over-mocking (8/8), no respx integration test | High | all |
| 11 | plugin/test_gateway.py | Over-mocking (18/21), no real PipelineRunner integration | High | all |
| 12 | test_adversarial.py | os.environ.pop without monkeypatch | High | 242-257 |
| 13 | test_reasoning.py | run_react_loop tests 100% mocked, no real subprocess test | Medium | all |
| 14 | test_reflection.py | Mixed mock/real in same class, mock test verifies call counts only | Medium | 196-217 |
| 15 | test_validation.py | Weak assertion `result is None or result` | Medium | 184 |
| 16 | test_lessons.py | Range assertion `1 <= call_count <= 5` instead of exact | Medium | 297 |
| 17 | conftest.py | Unused fixtures: mock_paperclip, mock_agent_squad | Medium | 58-109 |
| 18 | test_cli.py | Weak assertion accepts any of 4 statuses | Low | 203 |
| 19 | test__state_minimal.py | Unused import `time` at module level | Low | 5 |
| 20 | test_retry.py | TDD artifact: try/except ImportError should be removed | Low | 194-205 |

---

## Prioritized Action List (Top 15 Fixes)

### 1. [Critical] test_runner.py:339 — Eliminate global `/tmp/` file dependency
Replace `Path("/tmp/clawpipe-test-attempt-counter").unlink(missing_ok=True)` with a `tmp_path`-scoped counter file. Pass the counter path to the fixture script via an environment variable. This prevents cross-run interference in parallel CI.

### 2. [Critical] integrations/test_clawwrap.py — Add respx integration tests
Add at minimum 3 respx-based tests that validate real HTTP request construction (URL, JSON body, headers) for `verify_outbound`. The outbound gate is a security boundary; mock-only coverage is insufficient. Model after `integrations/test_mem0.py` which has both mock and respx layers.

### 3. [Critical] test_lessons.py — Fix env var pollution from prime_lessons
`prime_lessons` sets `os.environ["CLAWPIPE_PRIOR_FAILURES"]` and `os.environ["CLAWPIPE_MEM0_CONTEXT"]` as side effects. Add an `autouse` fixture (similar to `test_quality.py`'s `clean_quality_env`) that uses `monkeypatch.delenv` for BOTH env vars AFTER each test, not just before.

### 4. [Critical] test_contracts.py + test__contracts_minimal.py — Remove conditional assertion
Replace `if hasattr(violation, "violations"): assert len(violation.violations) == 2` with an unconditional `assert hasattr(violation, "violations")` followed by `assert len(violation.violations) == 2`. If the attribute is missing, the test should fail, not silently pass.

### 5. [High] test_adversarial.py:242-257 — Use monkeypatch for os.environ
Replace manual `os.environ.pop("CLAWPIPE_MODEL", None)` / try-finally restoration with `monkeypatch.delenv("CLAWPIPE_MODEL", raising=False)` and `monkeypatch.setenv("CLAWPIPE_MODEL", ...)`. This is guaranteed cleanup via pytest.

### 6. [High] integrations/test_opik.py — Add respx or real-SDK integration test
Add at least one test that exercises real Opik SDK behavior (even if against a test server or with `respx`). Current 12-mock / 10-test ratio means the tests only verify that `MagicMock` returns what was configured.

### 7. [High] integrations/test_paperclip.py — Add respx integration test
Add respx-based tests to validate request URL paths, JSON bodies, and error handling. Same pattern as the fix for test_clawwrap.py.

### 8. [High] plugin/test_gateway.py — Add one real-runner integration test
Add at least one test that calls `handle_tool_call({"action": "run", ...})` with a real minimal pipeline config (using fixture scripts) and verifies the returned dict has correct structure from a real `Envelope.model_dump()`.

### 9. [High] test_triggers.py:182-213 — Replace datetime patching with freezegun
Install `freezegun` or `time-machine` and replace `patch("clawpipe.triggers.datetime")` with `@freeze_time("2026-03-24 14:10:00")`. This eliminates the fragile `side_effect = lambda *a, **kw: datetime(*a, **kw)` workaround and prevents silent MagicMock returns.

### 10. [High] test_runner.py:622 — Tighten ambiguous status assertion
Replace `assert envelope.status in ("failed", "ok")` with a specific expected status. If the parallel sidecar is mocked to fail, the expected status should be `"failed"`. Add a comment explaining the expected behavior.

### 11. [High] test_watchdog.py:224-229 — Add real auto-recover integration test
Add a test that exercises `auto_recover` with a real stalled state file, verifies the state file is updated to "stalled" status, and checks that the resume path is triggered (can still mock the actual stage execution, but state transitions should be real).

### 12. [Medium] test_mcp_server.py:186-200 — Verify tool delegation actually works
Replace `assert callable(tools["run"])` with an actual invocation: call `tools["run"](config_path="/tmp/nonexistent.yaml", pipeline_id="test")` and verify it returns an error dict (since the config does not exist). This tests real delegation.

### 13. [Medium] conftest.py — Remove unused fixtures
Remove or mark as `@pytest.fixture(autouse=False)` the `mock_paperclip` and `mock_agent_squad` fixtures. They inflate the conftest and are never used by any test. Verify with `rg mock_paperclip` and `rg mock_agent_squad`.

### 14. [Medium] test_reasoning.py — Add one real-subprocess ReAct test
Add a test in `TestRunReactLoop` that uses a real bash script (via `tmp_path`) instead of mocking `execute_stage`. The script should echo a success message. This validates the ReAct loop end-to-end.

### 15. [Medium] test_validation.py:184 — Tighten return value assertion
Replace `assert result is None or result` with `assert result is None` (if the API contract is to return None on success) or `assert result == expected_value`.

---

## Overall Assessment

The ClawPipe test suite is structurally sound with good TDD discipline. The majority of modules (config, dag, models, retry, rubric, state, quality, audit, event_log, guardrails, goals, priority, exploration, protocol) have excellent test quality with real I/O, precise assertions, and zero unnecessary mocking.

The weaknesses concentrate in two areas:

1. **Integration module tests** (clawwrap, paperclip, opik, gateway plugin): These are 100% mock-based with zero real HTTP validation. The outbound gate (`clawwrap`) is particularly concerning as a security boundary.

2. **Environment pollution**: Several tests modify `os.environ` directly (lessons, adversarial) or use shared filesystem paths outside `tmp_path` (runner), creating fragile test ordering dependencies.

The top 4 critical fixes should be addressed before the v0.5.0 release. The remaining high-priority items should be addressed in the next sprint.
