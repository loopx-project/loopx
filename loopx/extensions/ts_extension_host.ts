import { readFileSync } from "node:fs";
import { createInterface } from "node:readline";
import { pathToFileURL } from "node:url";

type JsonRecord = Record<string, unknown>;
interface IpcRequest { readonly id: number; readonly method: string; readonly params?: JsonRecord; }

const asObject = (v: unknown): JsonRecord | null =>
  typeof v === "object" && v !== null && !Array.isArray(v) ? (v as JsonRecord) : null;

const publicErrorType = (err: unknown): string =>
  err instanceof Error && typeof err.name === "string" && err.name.trim() ? err.name.trim() : "Error";

const boundedMsg = (err: unknown): string =>
  (err instanceof Error && typeof err.message === "string" ? err.message : String(err)).slice(0, 1000);

const errFrame = (err: unknown, message = boundedMsg(err)): JsonRecord =>
  ({ ok: false, error_type: publicErrorType(err), error: message });

async function importAtVersion(modulePath: string, cacheKey: string): Promise<JsonRecord> {
  const baseUrl = pathToFileURL(modulePath).href;
  return (await import(cacheKey ? `${baseUrl}?v=${encodeURIComponent(cacheKey)}` : baseUrl)) as JsonRecord;
}

async function handleDoctor(params: JsonRecord): Promise<JsonRecord> {
  const modulePath = String(params.modulePath ?? "");
  const args = Array.isArray(params.args) ? params.args.map(String) : ["--doctor"];
  if (!modulePath) return { ok: false, error_type: "ValueError", error: "missing modulePath" };
  try {
    const mod = await importAtVersion(modulePath, String(params.cacheKey ?? ""));
    const doctorFn = mod.doctor ?? mod.doctorProvider;
    const probe = typeof doctorFn === "function" ? doctorFn : (mod.run ?? mod.runCli);
    if (typeof probe === "function") {
      const result: unknown = await probe(args);
      if (typeof result === "number" && result !== 0) {
        return { ok: false, error_type: "RuntimeError", error: "doctor_nonzero_exit" };
      }
      if (result === false || asObject(result)?.ok === false) {
        return { ok: false, error_type: "RuntimeError", error: "doctor_rejected" };
      }
      return { ok: true, pid: process.pid };
    }
    return { ok: false, error_type: "RuntimeError", error: "doctor_export_missing" };
  } catch (err) {
    return errFrame(err, publicErrorType(err));
  }
}

async function handleViewValidator(params: JsonRecord): Promise<JsonRecord> {
  const op = String(params.operation ?? "");
  const modulePath = String(params.modulePath ?? "");
  const exportName = String(params.exportName ?? "");
  if (!modulePath || !exportName) return { ok: false, status: "unavailable" };
  let mod: JsonRecord;
  try {
    mod = await importAtVersion(modulePath, String(params.cacheKey ?? ""));
  } catch {
    return { ok: false, status: "unavailable" };
  }
  const validator = mod[exportName];
  if (typeof validator !== "function") return { ok: false, status: "not_callable" };
  if (op === "resolve") return { ok: true, status: "ready", pid: process.pid };
  if (op !== "validate") return { ok: false, status: "unavailable" };
  try {
    return { ok: true, view: await validator(params.view), pid: process.pid };
  } catch (err) {
    return { ok: false, status: "rejected", error: boundedMsg(err) };
  }
}

async function handleHookFactory(params: JsonRecord, invokePort?: string): Promise<JsonRecord> {
  const modulePath = String(params.modulePath ?? "");
  const exportName = String(params.exportName ?? "");
  const context = asObject(params.context);
  if (!modulePath || !exportName || context === null || (invokePort !== undefined && !invokePort)) {
    return { ok: false, error_type: "ValueError", error: "invalid hook adapter parameters" };
  }
  try {
    const mod = await importAtVersion(modulePath, String(params.cacheKey ?? ""));
    const factory = mod[exportName];
    if (typeof factory !== "function") {
      return { ok: false, error_type: "ValueError", error: "hook adapter factory is unavailable" };
    }
    const produced = asObject(await factory(context));
    if (produced === null) {
      return { ok: false, error_type: "ValueError", error: "hook adapter factory must return an object" };
    }
    if (invokePort !== undefined) {
      const handler = produced[invokePort];
      if (typeof handler !== "function") {
        return { ok: false, error_type: "ValueError", error: "hook adapter port is unavailable" };
      }
      return { ok: true, result: await handler(asObject(params.kwargs) ?? {}), pid: process.pid };
    }
    const expected = Array.isArray(params.expectedPorts) ? params.expectedPorts.map(String).sort() : [];
    const keys = Object.keys(produced).sort();
    if (keys.length !== expected.length || keys.some((k, i) => k !== expected[i])) {
      return { ok: false, error_type: "ValueError", error: "hook adapter factory ports do not match manifest" };
    }
    if (keys.some((k) => typeof produced[k] !== "function")) {
      return { ok: false, error_type: "ValueError", error: "hook adapter factory returned a non-callable port" };
    }
    return { ok: true, ports: keys, pid: process.pid };
  } catch (err) {
    return errFrame(err);
  }
}

async function handleInvoke(params: JsonRecord): Promise<JsonRecord> {
  const modulePath = String(params.modulePath ?? "");
  const exportName = String(params.exportName ?? "");
  if (!modulePath || !exportName) return { ok: false, error_type: "ValueError", error: "missing modulePath or exportName" };
  try {
    const mod = await importAtVersion(modulePath, String(params.cacheKey ?? ""));
    const target = mod[exportName];
    if (typeof target !== "function") {
      return { ok: false, error_type: "ValueError", error: `export ${exportName} is not callable` };
    }
    return { ok: true, result: await target(params.payload), pid: process.pid };
  } catch (err) {
    return errFrame(err);
  }
}

async function handleStandaloneRun(params: JsonRecord): Promise<JsonRecord> {
  const modulePath = String(params.modulePath ?? "");
  const request = asObject(params.request);
  const args = Array.isArray(params.args) ? params.args.map(String) : [];
  if (!modulePath || request === null) {
    return { ok: false, error_type: "ValueError", error: "invalid standalone extension request" };
  }
  try {
    const mod = await importAtVersion(modulePath, String(params.cacheKey ?? ""));
    const runner = mod.runStandalone ?? mod.handleExtensionRequest ?? mod.executeRequest;
    if (typeof runner !== "function") {
      return { ok: false, error_type: "RuntimeError", error: "standalone runner export is missing" };
    }
    const res = asObject(await runner(request, args));
    return res === null
      ? { ok: false, error_type: "ValueError", error: "response_not_json_object" }
      : { ok: true, provider_result: res, pid: process.pid };
  } catch (err) {
    return errFrame(err);
  }
}

async function dispatchRequest(req: IpcRequest): Promise<JsonRecord> {
  const params = asObject(req.params) ?? {};
  switch (req.method) {
    case "ping": return { ok: true, pid: process.pid };
    case "doctor": return handleDoctor(params);
    case "view_validator": return handleViewValidator(params);
    case "hook_factory_validate": return handleHookFactory(params);
    case "hook_port_invoke": return handleHookFactory(params, String(params.portName ?? ""));
    case "invoke": return handleInvoke(params);
    case "standalone_run": return handleStandaloneRun(params);
    default: return { ok: false, error_type: "ValueError", error: `unsupported method: ${req.method}` };
  }
}

async function runCliMode(argv: readonly string[]): Promise<number> {
  const [modulePath, ...restArgs] = argv;
  if (!modulePath) {
    process.stderr.write("LoopX TS extension host failed: ValueError\n");
    return 2;
  }
  if (restArgs.includes("--doctor")) {
    const res = await handleDoctor({ modulePath, args: restArgs });
    if (res.ok === true) return 0;
    process.stderr.write(`LoopX TS extension provider failed: ${String(res.error_type ?? "Error")}\n`);
    return 2;
  }
  let requestObj: JsonRecord | null = null;
  try {
    requestObj = asObject(JSON.parse(readFileSync(0, "utf-8")) as unknown);
    if (requestObj === null) {
      process.stderr.write("LoopX TS extension provider failed: ValueError\n");
      return 2;
    }
  } catch {
    process.stderr.write("LoopX TS extension provider failed: JSONDecodeError\n");
    return 2;
  }
  const runResult = await handleStandaloneRun({ modulePath, args: restArgs, request: requestObj });
  if (runResult.ok !== true) {
    process.stderr.write(`LoopX TS extension provider failed: ${String(runResult.error_type ?? "RuntimeError")}\n`);
    return 2;
  }
  const providerResult = runResult.provider_result as JsonRecord;
  process.stdout.write(JSON.stringify(providerResult));
  return providerResult.ok === false ? 1 : 0;
}

async function main(): Promise<void> {
  const args = process.argv.slice(2);
  if (args[0] === "--stdio-ipc") {
    const rl = createInterface({ input: process.stdin, crlfDelay: Infinity });
    for await (const line of rl) {
      const trimmed = line.trim();
      if (!trimmed) continue;
      try {
        const parsed = JSON.parse(trimmed) as IpcRequest;
        process.stdout.write(`${JSON.stringify({ id: parsed.id, ...(await dispatchRequest(parsed)) })}\n`);
      } catch {
        process.stdout.write(`${JSON.stringify({ id: -1, ok: false, error_type: "JSONDecodeError", error: "invalid JSON frame" })}\n`);
      }
    }
    return;
  }
  if (args[0] === "--cli") {
    process.exitCode = await runCliMode(args.slice(1));
    return;
  }
  process.stderr.write("Usage: ts_extension_host.ts --stdio-ipc | --cli <module.ts> [args...]\n");
  process.exitCode = 2;
}

void main();
