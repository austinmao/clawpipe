# How ClawPipe Implements the 21 Agentic Design Patterns

This document explains how each of the 21 agentic design patterns from Gulli & Sauco's taxonomy is implemented in ClawPipe, with code references, configuration examples, and comparisons to reference implementations.

**Pattern taxonomy source**: [Mathews-Tom/Agentic-Design-Patterns](https://github.com/Mathews-Tom/Agentic-Design-Patterns)
**Production reference**: [papadopouloskyriakos/agentic-chatops](https://github.com/papadopouloskyriakos/agentic-chatops)
**Swarm reference**: [dsifry/metaswarm](https://github.com/dsifry/metaswarm)

---

## Part 1: Foundational Patterns

### 1. Prompt Chaining (3/3)

**What it is**: Breaking complex problems into sequential steps where each step's output feeds the next.

**How ClawPipe implements it**:
- Stages are sequenced via `depends_on` fields creating a directed acyclic graph (DAG)
- Path template resolution passes variables between stages (`${pipeline_id}`, `${base}`)
- Output contracts enforce data quality between steps — if a stage's output doesn't match its contract, the pipeline fails before the next stage runs
- Event log (`pipeline.jsonl`) captures stdout from each stage for downstream consumption

**Key files**: `runner.py` (`_execute()` loop), `config.py` (path template resolution), `contracts.py` (output validation)

**Config example**:
```yaml
stages:
  - name: extract-data
    command: scripts/extract.sh
    output_contract: contracts/extract-output.yaml
  - name: transform
    command: scripts/transform.sh
    depends_on: [extract-data]
  - name: load
    command: scripts/load.sh
    depends_on: [transform]
```

**What makes it production-grade**: Output contract enforcement between steps. Neither LangChain's LCEL chains nor agentic-chatops's n8n workflows validate inter-step data.

---

### 2. Routing (2/3)

**What it is**: Classifying intent and directing workflow to the appropriate handler.

**How ClawPipe implements it**:
- `routing.py`: `route_pipeline()` scores each pipeline config against the intent using keyword overlap
- `check_health()` deprioritizes unhealthy services before routing
- Model-level routing: `model_router.py` classifies stage complexity and selects haiku/sonnet/opus
- Condition routing: `$approval.value == send_now` expressions route based on approval choices

**Key files**: `routing.py`, `model_router.py`, `runner.py` (condition evaluation)

**CLI**:
```bash
clawpipe route --intent "Build a 3-email sequence" --config-dir pipelines/ --json
```

**Why 2/3**: Routing is a pre-run utility (selects WHICH pipeline), not an in-execution decision. agentic-chatops integrates routing into their 3-tier escalation with confidence thresholds — a deeper integration.

---

### 3. Parallelization (3/3)

**What it is**: Running independent tasks concurrently to reduce latency.

**How ClawPipe implements it**:
- `dag.py`: Modified Kahn's algorithm computes execution waves from `depends_on` graph
- `runner.py`: `ThreadPoolExecutor` dispatches stages within the same wave concurrently
- Shared output conflict detection at config load time prevents parallel write collisions
- `wave_dispatched` events track which stages ran in parallel
- Partial failure handling preserves successful stage artifacts when a sibling fails

**Key files**: `dag.py` (`compute_execution_waves()`), `runner.py` (wave dispatch block)

**Config example** (diamond DAG):
```yaml
stages:
  - name: fetch
    command: scripts/fetch.sh
  - name: process-images
    depends_on: [fetch]      # wave 1 — runs in parallel with process-text
  - name: process-text
    depends_on: [fetch]      # wave 1 — runs in parallel with process-images
  - name: assemble
    depends_on: [process-images, process-text]  # wave 2 — waits for both
```

**What makes it production-grade**: DAG conflict detection (unique to ClawPipe) catches cases where parallel stages write to the same artifact path — a class of bug that other implementations silently allow.

---

### 4. Reflection (3/3)

**What it is**: An agent evaluating its own output against criteria, then iteratively refining it.

**How ClawPipe implements it**:
- `reflection.py`: `run_reflection_loop()` orchestrates produce→critique→revise cycles
- YAML rubrics define pass/fail criteria with weighted dimensions and thresholds
- Fresh reviewer isolation: critic receives zero prior context (`reviewer_isolation: fresh`)
- Feedback injection: `CLAWPIPE_CRITIC_FEEDBACK` env var carries rubric feedback to the next iteration
- Escalation: after `max_iterations`, returns `needs_approval` envelope for human review

**Key files**: `reflection.py`, `rubric.py` (evaluator), `runner.py` (reflection stage dispatch)

**Config example**:
```yaml
- name: generate-copy
  type: reflection
  command: scripts/generate.sh
  reflection:
    rubric_path: rubrics/email-content.yaml
    max_iterations: 3
    reviewer_isolation: fresh
```

**Rubric file**:
```yaml
name: email-content
criteria:
  - name: brand-voice
    weight: 0.3
    threshold: 0.7
  - name: cta-clarity
    weight: 0.4
    threshold: 0.6
  - name: structure
    weight: 0.3
    threshold: 0.5
```

**What makes it production-grade**: Rubric-based evaluation with weighted criteria is more structured than agentic-chatops's AGREE/DISAGREE/AUGMENT verdicts or MetaSwarm's agent self-evaluation.

---

### 5. Tool Use (3/3)

**What it is**: Agents interacting with external systems via structured function calls.

**How ClawPipe implements it**:
- OpenClaw gateway plugin: 9 actions (run/resume/show/lessons/watch/goals/factory/trigger/rubric-gen) via `POST /tools/invoke`
- MCP server: 5 tools exposed via FastMCP (STDIO + HTTP transport)
- CLI: 12 subcommands for direct invocation

**Key files**: `extensions/clawpipe/index.ts` (gateway plugin), `mcp_server.py` (MCP server), `cli.py`

---

### 6. Planning (2/3)

**What it is**: Decomposing complex objectives into manageable steps with dependency management.

**How ClawPipe implements it**:
- `factory.py`: `parse_intent()` extracts domain/count/target from natural language
- `decompose_stages()` maps to stage templates with agent assignments
- `generate_config()` produces valid pipeline YAML with `depends_on` chains
- `validate_stage_paths()` verifies referenced scripts exist on disk
- Optional LLM refinement via `CLAWPIPE_PLANNER_CMD` environment variable

**Key files**: `factory.py`

**CLI**:
```bash
clawpipe factory --intent "Build a 3-email welcome sequence for retreat signups" --json
```

**Why 2/3**: Template-based, not adaptive. agentic-chatops builds plans from 7 context layers; MetaSwarm uses a 3-agent pipeline (Researcher→Architect→Reviewer). ClawPipe's path validation (from MetaSwarm) is a strength, but the planner doesn't reason about trade-offs.

---

### 7. Multi-Agent Collaboration (3/3)

**What it is**: Specialized agents cooperating to solve complex problems.

**How ClawPipe implements it**:
- `stage.py`: `dispatch_agent()` POSTs to the OpenClaw gateway to spawn an agent session
- Runner handles `type: agent_dispatch` — dispatches to named agent, captures output, handles timeout
- Fallback: if gateway unavailable, runs the stage's `command` field as a shell process
- Agent capability declaration via `agent_id` field on stages

**Key files**: `stage.py` (`dispatch_agent()`), `runner.py` (agent_dispatch handling)

**Config example**:
```yaml
- name: generate-copy
  type: agent_dispatch
  agent_id: copywriter
  command: echo "fallback if gateway unavailable"
  timeout: 300
```

**Design decision**: ClawPipe dispatches work TO agents but doesn't manage agent lifecycle — that's the OpenClaw gateway's job. This matches the principle of separation of concerns. (Inspired by agentic-chatops's 3-tier architecture.)

---

## Part 2: Advanced Systems

### 8. Memory Management (3/3)

**What it is**: Retaining and utilizing information from past interactions.

**How ClawPipe implements it**:
- `integrations/rag.py`: `retrieve_context()` aggregates from Mem0 (vector store) and local lessons (JSONL)
- `validate_retrieval()`: filters chunks older than `max_age_days` (freshness check)
- `update_helpfulness()`: tracks usage and success correlation per chunk
- `prime_lessons()`: injects prior failure patterns via `CLAWPIPE_PRIOR_FAILURES` env var
- Dual-write: lessons stored to both file and Mem0 for cross-session persistence

**Key files**: `integrations/rag.py`, `lessons.py` (`prime_lessons()`), `integrations/mem0.py`

**Config example**:
```yaml
- name: generate-copy
  rag_sources: [mem0, lessons]
  rag_threshold: 0.6
```

**What makes it production-grade**: Freshness validation + helpfulness tracking. Inspired by MetaSwarm's `usageCount`/`helpfulCount` per fact and agentic-chatops's 90-day time window.

---

### 9. Learning & Adaptation (3/3)

**What it is**: Evolving behavior based on experience.

**How ClawPipe implements it**:
- `extract_lessons()`: pulls failure patterns from event logs post-run
- `prime_lessons()`: injects top failure patterns before the next run of the same pipeline type
- `track_error_frequency()`: counts recurring error signatures across runs
- `check_skill_evolution()`: auto-generates SKILL.md candidates when patterns recur 5+ times
- `mine_event_log()`: finds recurring patterns (count >= 3) in the event log
- `transform_to_principle()`: elevates raw patterns into actionable principles (from MetaSwarm's TRANSFORM step)
- `measure_priming_effectiveness()`: compares failure rates of primed vs unprimed runs

**Key files**: `lessons.py` (all learning functions), `runner.py` (post-run wiring)

**CLI**:
```bash
clawpipe learning --effectiveness --pipeline-type website-build --json
```

**What makes it production-grade**: Closed-loop measurement. The TRANSFORM step (adapted from MetaSwarm) elevates observations into principles. The effectiveness metric proves whether learning actually helps.

---

### 10. Model Context Protocol (3/3)

**What it is**: A universal adapter for standardized communication between LLMs and external systems.

**How ClawPipe implements it**:
- `mcp_server.py`: FastMCP server exposing 5 tools (run, show, resume, goals, factory)
- STDIO transport: `clawpipe-mcp` entry point for local clients (Claude Desktop, Cursor)
- HTTP transport: `clawpipe-mcp --transport http --port 8741` for remote clients
- Tool schemas auto-generated from function signatures and type hints

**Key files**: `mcp_server.py`

**Usage**:
```bash
# Any MCP client can connect:
clawpipe-mcp  # STDIO (local)
clawpipe-mcp --transport http --port 8741  # HTTP (remote)
```

---

### 11. Goal Setting & Monitoring (3/3)

**What it is**: Giving agents specific objectives with measurable success criteria and progress tracking.

**How ClawPipe implements it**:
- `goals.py`: `load_goals()` parses goals from pipeline config
- `evaluate_goals()`: resolves `metric_ref` to actual values (quality_score.composite, opik.cost, webhook URLs)
- `compute_trend()`: compares last N evaluations to determine improving/declining/stable
- `fetch_webhook_metric()`: retrieves external KPIs via HTTP GET
- `goal_evaluated`/`goal_alert` events emitted post-run

**Key files**: `goals.py`, `runner.py` (post-run goal evaluation)

**Config example**:
```yaml
goals:
  - name: quality-target
    metric_ref: "quality_score.composite"
    target: ">= 0.8"
    alert_threshold: 0.7
  - name: cost-budget
    metric_ref: "opik.cost"
    target: "<= 5.0"
```

---

## Part 3: Production Concerns

### 12. Exception Handling & Recovery (3/3)

**What it is**: Detecting failures, implementing mitigation, and restoring functionality.

**How ClawPipe implements it**:
- `retry.py`: 7 failure classes — permissions, rate_limit, external, engineering, validation, data, content
- `is_retryable()`: only external, rate_limit, data classes are retryable
- `calculate_backoff()`: exponential, linear, or none strategies
- `watchdog.py`: detects stalled pipelines (stage running beyond timeout × multiplier)
- Every optional integration (Opik, BEADS, Mem0, MCP, RAG) degrades gracefully with try/except

**Key files**: `retry.py`, `watchdog.py`, `runner.py` (retry loop)

**What makes it production-grade**: Formal failure taxonomy with classified retry decisions. agentic-chatops has 47 error guards but no retry logic. ClawPipe is the only implementation with this classification.

---

### 13. Human-in-the-Loop (3/3)

**What it is**: Integrating human oversight into AI workflows.

**How ClawPipe implements it**:
- `approval.py`: multi-option gates with 4+ structured choices (not binary yes/no)
- `check_approval_timeout()`: auto-selects default option after configured duration
- `ApprovalResponse`: captures operator_id, channel, reasoning, metadata
- `$approval.value == send_now` condition routing based on selected option
- Backward-compatible: `approved=True/False` boolean still works for simple gates

**Key files**: `approval.py`, `runner.py` (approval gate + resume handling)

**Config example**:
```yaml
- name: review
  type: approval
  approval_options:
    - value: send_now
      label: "Send Now"
    - value: schedule
      label: "Schedule for Later"
    - value: revise
      label: "Send Back for Revision"
    - value: cancel
      label: "Cancel"
  approval_timeout: "4h"
```

---

### 14. Knowledge Retrieval / RAG (3/3)

**What it is**: Retrieving external knowledge to augment AI generation.

**How ClawPipe implements it**:
- `integrations/rag.py`: `retrieve_context()` aggregates from Mem0 + local lessons
- `LessonType` enum: 8 typed categories (error, resolution, optimization, pattern, constraint, dependency, performance, configuration)
- `max_age_days` parameter: time-windowed retrieval filters stale chunks
- Quality integration: feedback dimension in quality scorer boosted when RAG context correlates with success
- `CLAWPIPE_RAG_CONTEXT` env var injected pre-stage

**Key files**: `integrations/rag.py`, `quality.py` (RAG quality boost), `runner.py` (pre-stage injection)

**Config example**:
```yaml
- name: generate-copy
  rag_sources: [mem0, lessons]
  rag_threshold: 0.6
```

**What makes it production-grade**: Typed lesson categories (from MetaSwarm) + time-windowed retrieval (from agentic-chatops's 90-day window) + quality measurement.

---

## Part 4: Multi-Agent Architectures

### 15. Inter-Agent Communication / A2A (3/3)

**What it is**: Standardized communication between agents built on different frameworks.

**How ClawPipe implements it**:
- `agent_card.py`: `get_agent_card()` returns a Google ADK-format Agent Card with capabilities and skills
- `protocol.py`: `MessageBus` for typed pub/sub messaging between stages
- `validate_message()`: JSON schema validation on message data
- `create_isolated_bus()`: adversarial review stages get an empty bus (architectural invariant from MetaSwarm)
- `CrossPipelineEnvelope`: structured trigger data with `correlationId` for cross-pipeline communication

**Key files**: `agent_card.py`, `protocol.py`, `runner.py` (Agent Card publish + message injection + adversarial isolation)

**Agent Card output**:
```json
{
  "name": "ClawPipe",
  "version": "0.5.0",
  "capabilities": {"streaming": false},
  "skills": [
    {"id": "pipeline-run", "name": "Run Pipeline", "tags": ["orchestration"]},
    {"id": "pipeline-factory", "name": "Generate Pipeline", "tags": ["planning"]}
  ]
}
```

---

### 16. Resource-Aware Optimization (3/3)

**What it is**: Dynamically selecting models based on task complexity.

**How ClawPipe implements it**:
- `model_router.py`: `classify_complexity()` — formula: `0.4 × input_size_score + 0.3 × failure_rate_score + 0.3 × stage_type_score`
- `resolve_model()`: complexity < 0.3 → haiku, 0.3-0.7 → sonnet, > 0.7 → opus
- `reasoning_mode` per stage: explicit override (simple/standard/extended/auto/react)
- `model_routed` events track decisions for observability

**Key files**: `model_router.py`, `runner.py` (model routing per stage)

**Config example**:
```yaml
stages:
  - name: format-output
    reasoning_mode: simple     # → haiku (cheap, fast)
  - name: generate-copy
    reasoning_mode: extended   # → opus (deep reasoning)
  - name: classify-input
    reasoning_mode: auto       # → auto-classified by complexity
```

---

### 17. Reasoning Techniques (3/3)

**What it is**: Structured multi-step cognitive processes for complex problems.

**How ClawPipe implements it**:
- `reasoning.py`: `run_react_loop()` — thought→action→observation cycle
- `generate_thought()`: derives what the stage should achieve from its config
- `evaluate_observation()`: checks if action result matches the thought
- `reasoning_step` events log each cycle with thought, action_result, observation, passed
- Wired into runner: `reasoning_mode: react` or `react_config` triggers the loop

**Key files**: `reasoning.py`, `runner.py` (ReAct dispatch)

**Config example**:
```yaml
- name: investigate
  command: scripts/investigate.sh
  reasoning_mode: react
  react_config:
    max_iterations: 3
```

---

### 18. Guardrails & Safety (3/3)

**What it is**: Multi-layered protective mechanisms ensuring safe operation.

**How ClawPipe implements it**:
- `guardrails.py`: expression evaluation (`contact_count <= 10000`)
- 3 `on_fail` actions: `block` (fail immediately), `require_approval` (pause for human), `warn` (log and continue)
- Pre-run enforcement: guardrails evaluated before any stage executes
- `audit.py`: mandatory per-run audit logging (every run produces an AuditEntry)
- `guardrail_blocked`/`guardrail_checked` events for observability

**Key files**: `guardrails.py`, `audit.py`, `runner.py` (pre-run guardrail evaluation)

**Config example**:
```yaml
guardrails:
  - name: contact-limit
    check: "contact_count <= 10000"
    on_fail: block
    severity: critical
  - name: cost-budget
    check: "estimated_cost <= 50.0"
    on_fail: require_approval
```

---

### 19. Evaluation & Monitoring (3/3)

**What it is**: Continuous assessment of agent performance in production.

**How ClawPipe implements it**:
- `quality.py`: 5-dimension scoring — confidence (25%), cost (15%), completeness (25%), feedback (20%), speed (15%)
- Rolling baseline from last N runs per pipeline type
- Regression detection: alerts when composite drops > 20% below baseline
- `integrations/opik.py`: per-stage Opik spans with model, duration, failure class
- Pipeline-level Opik trace aggregating all spans with composite quality score

**Key files**: `quality.py`, `integrations/opik.py`, `runner.py` (quality scoring + Opik spans)

---

### 20. Prioritization (3/3)

**What it is**: Ranking tasks by significance, urgency, and dependencies.

**How ClawPipe implements it**:
- `priority.py`: `PriorityQueue` replaces FIFO EventQueue
- `score_event()`: urgency_weight (webhook=80, pipeline_complete=60, schedule=40) + pipeline_importance + time_decay_bonus
- `reprioritize()`: +1.0 per minute in queue prevents starvation of low-priority events
- Overflow eviction: when queue is full, lowest-priority event is evicted for higher-priority arrival

**Key files**: `priority.py`, `triggers.py` (wired as replacement for EventQueue)

---

### 21. Exploration & Discovery (3/3)

**What it is**: Proactively seeking novel information beyond reactive optimization.

**How ClawPipe implements it**:
- `exploration.py`: `generate_exploration_template()` — creates a pipeline with reflection + approval + advisory goals
- `extract_discovery_triggers()`: mines event logs for recurring failure patterns that suggest investigation
- `map_finding_to_goal()`: converts findings to goal evaluations (advisory, not failures)
- Factory integration: intents containing "explore"/"discover"/"investigate" auto-generate exploration templates
- Wired into runner post-run: discovery triggers extracted after every pipeline completion

**Key files**: `exploration.py`, `factory.py` (exploration intent detection), `runner.py` (post-run discovery)

**Design principle** (from agentic-chatops): Exploration pipelines are SEPARATE from execution pipelines. Findings are KPI data points, not pipeline failures.

---

## Test Coverage

844 tests across 39 test files, 84% code coverage.

Every pattern has:
- Unit tests for the module's public API
- Integration tests through `PipelineRunner.run()` verifying the feature produces events in the JSONL log

```bash
pytest tests/ -v --cov=clawpipe
```
