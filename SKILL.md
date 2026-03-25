---
name: clawpipe
description: "Run a pipeline / resume an approval gate / check pipeline status / watch for stalled pipelines"
version: "0.1.0"
permissions:
  filesystem: read
  network: false
triggers:
  - command: /clawpipe
metadata:
  openclaw:
    emoji: "⚙️"
    requires:
      bins: ["python3"]
      env: []
---

## Overview

ClawPipe runs config-driven pipelines with approval gates, retry, and resume. Each run produces an **Envelope** — a JSON dict with a `status` field that drives the next action.

Possible statuses:
- `ok` — all stages completed
- `needs_approval` — pipeline paused at an approval gate; user decision required
- `failed` — a stage failed and retries are exhausted; may be resumable
- `cancelled` — pipeline was rejected at an approval gate

## Tool Invocation

```
clawpipe(action="run", config_path="<path/to/pipeline.yaml>", pipeline_id="<id>")
```

`pipeline_id` is optional for `run`; ClawPipe generates one if omitted. All other actions require `pipeline_id`.

### Available Actions

| Action | Description |
|--------|-------------|
| `run` | Start a new pipeline run from a config file |
| `resume` | Resume a paused or failed pipeline |
| `show` | Get current stage-by-stage status of a run |
| `lessons` | Retrieve extracted lessons from a completed run |
| `watch` | Scan for stalled pipeline runs |

## Approval Protocol

When `status == "needs_approval"`:

1. The Envelope contains `stage`, `preview`, `resumeToken`, and `options` (`["approve", "reject"]`).
2. Present the `preview` to the user.
3. Ask the user: "Approve this step? (yes / no)"
4. Call `resume` with the user's decision:
   - Approved: `clawpipe(action="resume", config_path="...", pipeline_id="...", approved=True)`
   - Rejected: `clawpipe(action="resume", config_path="...", pipeline_id="...", approved=False)`

## Resume Protocol

To resume any paused or failed run:

```
clawpipe(action="resume", config_path="<path/to/pipeline.yaml>", pipeline_id="<id>", approved=True)
```

- `approved` is only required for approval gate resumes.
- Omit `approved` to resume a failed stage (retry from last failed stage).

## Error Protocol

When `status == "failed"`:

1. Surface `error` and `failure_class` to the user.
2. `failure_class` values: `permissions`, `rate_limit`, `external`, `engineering`, `validation`, `data`, `content`.
3. If `resumable == True`, offer to retry: `clawpipe(action="resume", config_path="...", pipeline_id="...")`
4. If `resumable == False`, the run cannot continue; a new run is required.

## Example Pipeline Config

```yaml
pipeline:
  name: my-pipeline
  version: "1.0.0"
  description: "Example three-stage pipeline with approval gate"

defaults:
  timeout: 120
  max_retries: 2
  backoff: exponential

paths:
  base: "/tmp/clawpipe-runs/${pipeline_id}"

stages:
  - name: prepare
    command: "echo 'Preparing artifacts'"

  - name: review
    type: approval
    depends_on: [prepare]
    preview_template: "Artifacts are ready. Approve to proceed with deployment?"

  - name: deploy
    command: "echo 'Deploying'"
    depends_on: [review]
    condition: "$review.approved"
```
