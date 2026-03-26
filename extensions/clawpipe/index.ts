// @ts-nocheck
// ClawPipe — OpenClaw gateway bridge plugin
// Registers `clawpipe` tool and delegates to Python CLI via child_process.
// Uses @ts-nocheck to avoid openclaw/plugin-sdk import resolution bug (#53002)

import { execFile } from "node:child_process";
import path from "node:path";
import { promisify } from "node:util";

const execFileAsync = promisify(execFile);
const DEFAULT_TIMEOUT_MS = 60_000;

function resolveConfig(api) {
  const cfg = api?.pluginConfig ?? {};
  const repoRoot = (typeof cfg.repoRoot === "string" && cfg.repoRoot.trim()) ||
    process.env.OPENCLAW_WORKSPACE || process.cwd();
  const pythonBin = (typeof cfg.pythonBin === "string" && cfg.pythonBin.trim()) ||
    path.join(repoRoot, "clawpipe", ".venv", "bin", "python");
  const timeoutMs = (typeof cfg.timeoutMs === "number" && Number.isFinite(cfg.timeoutMs))
    ? cfg.timeoutMs : DEFAULT_TIMEOUT_MS;
  return { repoRoot, pythonBin, timeoutMs };
}

function textResult(payload) {
  return { content: [{ type: "text", text: JSON.stringify(payload) }] };
}

async function runCli(pythonBin, repoRoot, args, timeoutMs) {
  const { stdout, stderr } = await execFileAsync(
    pythonBin, ["-m", "clawpipe", ...args, "--json"],
    {
      cwd: repoRoot, timeout: timeoutMs, maxBuffer: 2 * 1024 * 1024,
      env: { ...process.env, PYTHONPATH: path.join(repoRoot, "clawpipe", "src") },
    }
  );
  const raw = stdout.trim();
  if (!raw) throw new Error(`clawpipe CLI empty stdout${stderr ? ` (${stderr.trim()})` : ""}`);
  try { return JSON.parse(raw); }
  catch { throw new Error(`clawpipe non-JSON: ${raw.slice(0, 500)}`); }
}

export function register(api) {
  const { repoRoot, pythonBin, timeoutMs } = resolveConfig(api);

  api.registerTool({
    name: "clawpipe",
    description: "Run, resume, show, or watch config-driven pipelines. Returns Envelope JSON.",
    parameters: {
      type: "object",
      additionalProperties: false,
      properties: {
        action: { type: "string", enum: ["run","resume","show","lessons","watch","goals","factory","trigger","rubric-gen","heartbeat"], description: "Action to perform" },
        config_path: { type: "string", description: "Path to pipeline YAML config" },
        pipeline_id: { type: "string", description: "Pipeline run identifier" },
        approved: { type: "boolean", description: "Resume: true=approve, false=reject" },
        runs_dir: { type: "string", description: "Watch: directory to scan" },
        reasoning_mode: { type: "string", enum: ["simple","standard","extended","auto"] },
        intent: { type: "string", description: "Factory: natural language intent" },
        modify: { type: "string", description: "Factory: modification to apply" },
        trigger_action: { type: "string", enum: ["list","enable","disable","fire"] },
        option_value: { type: "string", description: "Resume: selected approval option" },
        last_n: { type: "number", description: "Goals: number of recent runs" },
        stage: { type: "string", description: "Rubric-gen/heartbeat: stage name" },
        stage_result: { type: "string", description: "Resume: agent dispatch result" },
        stage_error: { type: "string", description: "Resume: agent dispatch error" },
        cost: { type: "number", description: "Resume: dispatch cost" },
        progress: { type: "string", description: "Heartbeat: progress text" },
      },
      required: ["action"],
    },
    async execute(_id, params) {
      const action = String(params.action);
      const args = [action];
      if (params.config_path) args.push("--config", String(params.config_path));
      if (params.pipeline_id) args.push("--pipeline-id", String(params.pipeline_id));

      switch (action) {
        case "run":
          if (params.reasoning_mode) args.push("--reasoning-mode", String(params.reasoning_mode));
          break;
        case "resume":
          if (params.approved === true) args.push("--approved");
          else if (params.approved === false) args.push("--rejected");
          if (params.option_value) args.push("--option-value", String(params.option_value));
          if (params.stage_result != null) args.push("--stage-result", String(params.stage_result));
          if (params.stage_error != null) args.push("--stage-error", String(params.stage_error));
          if (params.cost != null) args.push("--cost", String(params.cost));
          break;
        case "watch":
          if (params.runs_dir) args.push("--runs-dir", String(params.runs_dir));
          break;
        case "goals":
          if (params.last_n) args.push("--last-n", String(params.last_n));
          break;
        case "factory":
          if (params.intent) args.push("--intent", String(params.intent));
          if (params.modify) args.push("--modify", String(params.modify));
          break;
        case "trigger":
          if (params.trigger_action) args.push("--action", String(params.trigger_action));
          break;
        case "rubric-gen":
          if (params.stage) args.push("--stage", String(params.stage));
          break;
        case "heartbeat":
          if (params.stage) args.push("--stage", String(params.stage));
          if (params.progress) args.push("--progress", String(params.progress));
          break;
      }

      try {
        return textResult(await runCli(pythonBin, repoRoot, args, timeoutMs));
      } catch (err) {
        return textResult({ status: "error", error: err.message || String(err), action });
      }
    },
  });

  console.log("[clawpipe] tool registered");
}

export function activate(api) { register(api); }
export default { register, activate };
