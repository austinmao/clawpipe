# ClawPipe

Config-driven pipeline orchestration engine for [OpenClaw](https://openclaw.ai).

ClawPipe wraps multi-step agent workflows with declarative YAML configs, automatic retry, reflection loops, quality scoring, goal tracking, and human-in-the-loop approval gates.

## Features

**v0.1.0 — Execution Layer**
- Sequential and DAG-based stage execution
- Automatic retry with 7 failure classes
- Contract enforcement on stage outputs
- Human-in-the-loop approval gates
- Unified JSONL event logging
- Lesson extraction from failures
- Watchdog stall detection

**v0.2.0 — Intelligence Layer**
- Reflection loops (produce-critique-revise with rubric evaluation)
- Dynamic model selection (haiku/sonnet/opus per stage complexity)
- 5-dimension quality scoring with regression detection
- LLM-as-judge learning engine with skill evolution
- Opik observability integration
- BEADS dependency graph coordination

**v0.3.0 — Production Polish**
- Multi-option approval gates with timeout and metadata
- Goal registry with KPI tracking and alerting
- Pipeline factory (generate configs from natural language intent)
- Cross-model adversarial review
- Event-driven triggers (webhook, cron, pipeline_complete)
- Guardrail enforcement (block/require_approval/warn)
- Auto-generated rubrics from contracts
- Mandatory audit logging

## Installation

```bash
pip install -e .
```

## Quick Start

### As an OpenClaw Gateway Tool

```json
{"tool": "clawpipe", "action": "run", "config_path": "pipelines/website-build.yaml"}
```

### CLI

```bash
clawpipe run --config pipeline.yaml --pipeline-id my-run-001 --json
clawpipe show --config pipeline.yaml --pipeline-id my-run-001 --json
clawpipe resume --config pipeline.yaml --pipeline-id my-run-001 --approved --json
clawpipe goals --config pipeline.yaml --json
clawpipe factory --intent "Build a 3-email welcome sequence" --json
clawpipe rubric-gen --config pipeline.yaml --stage generate-copy --json
clawpipe watch --json
clawpipe lessons --config pipeline.yaml --pipeline-id my-run-001 --json
```

## Pipeline Config

```yaml
pipeline:
  name: website-build
  version: "1.0"

defaults:
  timeout: 300
  max_retries: 2
  backoff: exponential
  reasoning_mode: standard

goals:
  - name: quality-target
    metric_ref: "quality_score.composite"
    target: ">= 0.8"

stages:
  - name: generate-copy
    type: reflection
    command: scripts/generate-copy.sh
    reflection:
      rubric_path: rubrics/email-content.yaml
      max_iterations: 3
    reasoning_mode: extended

  - name: review
    type: approval
    depends_on: [generate-copy]
    approval_options:
      - value: approve
        label: "Approve"
      - value: revise
        label: "Send Back"

  - name: deploy
    command: scripts/deploy.sh
    depends_on: [review]
    condition: "$review.approval.value == approve"

quality:
  weights: {confidence: 0.25, cost: 0.15, completeness: 0.25, feedback: 0.20, speed: 0.15}

paths:
  base: "memory/runs/${pipeline_id}"
  artifacts: "${base}/artifacts"
```

## Envelope Protocol

| Status | Meaning |
|--------|---------|
| `ok` | Pipeline completed — includes quality_score, goal_results, audit_entry_path |
| `needs_approval` | Paused at approval gate — includes options, timeout, preview |
| `failed` | Pipeline halted — resumable |
| `cancelled` | Operator rejected an approval gate |

## OpenClaw Suite

ClawPipe is part of the OpenClaw open-source toolchain:

| Package | Description | Repo |
|---------|-------------|------|
| **ClawPipe** | Config-driven pipeline orchestration engine | [austinmao/clawpipe](https://github.com/austinmao/clawpipe) |
| **ClawSpec** | Contract-first QA for skills and agents | [austinmao/clawspec](https://github.com/austinmao/clawspec) |
| **ClawWrap** | Outbound message routing and policy enforcement | [austinmao/clawwrap](https://github.com/austinmao/clawwrap) |
| **ClawAgentSkill** | Agent and skill discovery, security scanning | [austinmao/clawagentskill](https://github.com/austinmao/clawagentskill) |
| **ClawScaffold** | Agent and skill scaffolding and lifecycle management | [austinmao/clawscaffold](https://github.com/austinmao/clawscaffold) |

## Development

```bash
pip install -e ".[dev]"
pytest tests/ -v --cov=clawpipe
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for TDD workflow and extension points.

## License

Apache 2.0 — see [LICENSE](LICENSE).
