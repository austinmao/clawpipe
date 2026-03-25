# Contributing to ClawPipe

## Development Setup

Clone the monorepo and install the package in editable mode with dev dependencies:

```bash
cd /path/to/openclaw
pip install -e "clawpipe/[dev]"
```

Or from inside the `clawpipe/` directory:

```bash
pip install -e ".[dev]"
```

This installs the `clawpipe` CLI and all test/lint tooling (`pytest`, `pytest-cov`, `pytest-asyncio`, `respx`).

## TDD Workflow

ClawPipe follows strict test-driven development. Write tests before implementation:

1. Write a failing test in `tests/` that describes the behavior you need
2. Run the test suite to confirm it fails (`pytest tests/ -q`)
3. Implement the minimal code to make it pass
4. Re-run tests to confirm green
5. Refactor, then re-run

```bash
# RED: confirm new test fails
pytest tests/test_your_module.py -q

# GREEN: implement, then confirm pass
pytest tests/test_your_module.py -q

# FULL: run entire suite before committing
pytest tests/ -q
```

## Running Tests

```bash
# Full suite (quiet output)
pytest tests/ -q

# Verbose with test names
pytest tests/ -v

# Single test file
pytest tests/test_state.py -v

# Run a specific test by name
pytest tests/ -k "test_retry_on_transient" -v
```

Integration tests (Paperclip, Opik, Mem0, ClawWrap) live under `tests/integrations/` and require live services. They are skipped automatically when the relevant env vars or services are absent — do not mock them out.

## Coverage

```bash
# Run with coverage report
pytest tests/ --cov=clawpipe

# Show lines not covered
pytest tests/ --cov=clawpipe --cov-report=term-missing

# Generate HTML report
pytest tests/ --cov=clawpipe --cov-report=html
```

Minimum acceptable coverage: **80%** across all modules. Do not write tests solely to pad coverage numbers — test real behaviors.

## Linting

```bash
# Check for lint errors
ruff check src/

# Auto-fix safe issues
ruff check src/ --fix
```

The project uses `ruff` with `E`, `F`, `W`, `I`, `UP` rules at line length 120. All lint errors must be resolved before committing. `E501` (line too long) is ignored — prefer readable lines.

## Key Design Principles

### shell=False Is Non-Negotiable

All subprocess calls in `stage.py` use `shell=False`. This is a hard security requirement — never change it.

```python
# CORRECT — always split first, never pass shell=True
cmd_parts = shlex.split(command)
subprocess.run(cmd_parts, shell=False, ...)

# PROHIBITED — do not do this under any circumstances
subprocess.run(command, shell=True, ...)
```

The comment `# NEVER shell=True — security requirement` in `stage.py` is intentional. Do not remove it.

### shlex.split() Before subprocess

Commands arrive as strings from YAML pipeline configs. Always tokenize with `shlex.split()` before passing to `subprocess.run`. This handles quoted arguments correctly and prevents command injection.

### fcntl Advisory Locks for State Files

State files are YAML files protected by `fcntl` advisory locks (see `state.py`). This prevents concurrent pipeline runners from corrupting shared state. Do not replace fcntl locks with alternative locking schemes without a documented ADR.

### JSONL Append-Only Event Log

The event log (`event_log.py`) appends JSONL records — one JSON object per line, one line per event. Never overwrite or truncate the log. Append-only semantics are required for resume and lesson extraction.

### Envelope Protocol

The runner always returns one of four statuses: `ok`, `needs_approval`, `failed`, `cancelled`. New statuses must not be added without updating the OpenClaw gateway plugin and all callers.

## Adding a New Pipeline Stage Type

Pipeline stages are defined in `models.py` (`StageConfig`) and executed by `runner.py`. To add a new stage type:

1. Add the new `type` value to `StageConfig` in `models.py` (Pydantic model)
2. Write tests in `tests/test_runner.py` covering the new type's execution path
3. Add a dispatch branch in `runner.py` that handles the new type
4. Update `tests/test_models.py` to cover the new config schema
5. Add a contract assertion type in `contracts.py` if the stage produces a verifiable artifact
6. Document the new type in `README.md` under "Creating a Pipeline Config"

Follow the existing `approval` stage type as a reference implementation.

## Project Structure

```
clawpipe/
  src/clawpipe/
    models.py          # Pydantic config models (StageConfig, PipelineConfig)
    config.py          # YAML config loader and validator
    state.py           # Pipeline state machine with fcntl locks
    runner.py          # Pipeline execution loop
    stage.py           # Subprocess stage executor (shell=False enforced)
    retry.py           # Retry logic with 7 failure classes
    contracts.py       # Output contract assertions
    event_log.py       # JSONL append-only event logging
    watchdog.py        # Stall detection
    lessons.py         # Failure lesson extraction
    cli.py             # CLI entry point (clawpipe run/show/resume/watch/lessons)
  tests/
    test_models.py
    test_config.py
    test_state.py
    test_runner.py
    test_retry.py
    test_contracts.py
    test_event_log.py
    test_watchdog.py
    test_lessons.py
    test_cli.py
    integrations/      # Live-service integration tests
    plugin/            # Gateway plugin tests
```
