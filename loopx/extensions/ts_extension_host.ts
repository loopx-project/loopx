import { readFileSync } from "node:fs";
import { createInterface } from "node:readline";
import { pathToFileURL } from "node:url";

type JsonRecord = Record<string, unknown>;

interface IpcRequest {
  readonly id: number;
  readonly method: string;
  readonly params?: JsonRecord;
}

function asObject(value: unknown): JsonRecord | null {
  if (typeof value !== "object" || value === null || Array.isArray(value)) {
    return null;
  }
  return value as JsonRecord;
}

function publicErrorType(error: unknown): string {
  if (error instanceof Error && typeof error.name === "string" && error.name.trim()) {
    return error.name.trim();
  }
  return "Error";
}

function boundedErrorMessage(error: unknown): string {
  if (error instanceof Error && typeof error.message === "string") {
    return error.message.slice(0, 1000);
  }
  return String(error).slice(0, 1000);
}

async function importModuleAtVersion(
  modulePath: string,
  cacheKey: string,
): Promise<Record<string, unknown>> {
  const baseUrl = pathToFileURL(modulePath).href;
  const specifier = cacheKey ? `${baseUrl}?v=${encodeURIComponent(cacheKey)}` : baseUrl;
  return (await import(specifier)) as Record<string, unknown>;
}

async function handleDoctor(params: JsonRecord): Promise<JsonRecord> {
  const modulePath = String(params.modulePath ?? "");
  const cacheKey = String(params.cacheKey ?? "");
  const args = Array.isArray(params.args) ? params.args.map((item) => String(item)) : ["--doctor"];
  if (!modulePath) {
    return { ok: false, error_type: "ValueError", error: "missing modulePath" };
  }
  try {
    const mod = await importModuleAtVersion(modulePath, cacheKey);
    const doctorFn = mod.doctor ?? mod.doctorProvider ?? mod.doctorLarkTsProvider;
    if (typeof doctorFn === "function") {
      await doctorFn(args);
      return { ok: true, pid: process.pid };
    }
    const runFn = mod.run ?? mod.runCli;
    if (typeof runFn === "function") {
      const code = await runFn(args);
      if (typeof code === "number" && code !== 0) {
        return { ok: false, error_type: "RuntimeError", error: "doctor_nonzero_exit" };
      }
      return { ok: true, pid: process.pid };
    }
    return { ok: false, error_type: "RuntimeError", error: "doctor_export_missing" };
  } catch (error) {
    return {
      ok: false,
      error_type: publicErrorType(error),
      error: publicErrorMessageOrType(error),
    };
  }
}

function publicErrorMessageOrType(error: unknown): string {
  return publicErrorType(error);
}

async function handleViewValidator(params: JsonRecord): Promise<JsonRecord> {
  const operation = String(params.operation ?? "");
  const modulePath = String(params.modulePath ?? "");
  const exportName = String(params.exportName ?? "");
  const cacheKey = String(params.cacheKey ?? "");
  if (!modulePath || !exportName) {
    return { ok: false, status: "unavailable" };
  }
  let mod: Record<string, unknown>;
  try {
    mod = await importModuleAtVersion(modulePath, cacheKey);
  } catch {
    return { ok: false, status: "unavailable" };
  }
  const validator = mod[exportName];
  if (typeof validator !== "function") {
    return { ok: false, status: "not_callable" };
  }
  if (operation === "resolve") {
    return { ok: true, status: "ready", pid: process.pid };
  }
  if (operation !== "validate") {
    return { ok: false, status: "unavailable" };
  }
  try {
    const validated = await validator(params.view);
    return { ok: true, view: validated, pid: process.pid };
  } catch (error) {
    return {
      ok: false,
      status: "rejected",
      error: boundedErrorMessage(error),
    };
  }
}

async function handleHookFactoryValidate(params: JsonRecord): Promise<JsonRecord> {
  const modulePath = String(params.modulePath ?? "");
  const exportName = String(params.exportName ?? "");
  const cacheKey = String(params.cacheKey ?? "");
  const context = asObject(params.context);
  const expectedPorts = Array.isArray(params.expectedPorts)
    ? params.expectedPorts.map((item) => String(item))
    : [];
  if (!modulePath || !exportName || context === null) {
    return { ok: false, error_type: "ValueError", error: "invalid hook factory parameters" };
  }
  try {
    const mod = await importModuleAtVersion(modulePath, cacheKey);
    const factory = mod[exportName];
    if (typeof factory !== "function") {
      return { ok: false, error_type: "ValueError", error: "hook adapter factory is unavailable" };
    }
    const produced = asObject(await factory(context));
    if (produced === null) {
      return { ok: false, error_type: "ValueError", error: "hook adapter factory must return an object" };
    }
    const producedKeys = Object.keys(produced).sort();
    const expectedSorted = [...expectedPorts].sort();
    if (
      producedKeys.length !== expectedSorted.length ||
      producedKeys.some((key, index) => key !== expectedSorted[index])
    ) {
      return { ok: false, error_type: "ValueError", error: "hook adapter factory ports do not match manifest" };
    }
    for (const key of producedKeys) {
      if (typeof produced[key] !== "function") {
        return { ok: false, error_type: "ValueError", error: "hook adapter factory returned a non-callable port" };
      }
    }
    return { ok: true, ports: producedKeys, pid: process.pid };
  } catch (error) {
    return {
      ok: false,
      error_type: publicErrorType(error),
      error: boundedErrorMessage(error),
    };
  }
}

async function handleHookPortInvoke(params: JsonRecord): Promise<JsonRecord> {
  const modulePath = String(params.modulePath ?? "");
  const exportName = String(params.exportName ?? "");
  const cacheKey = String(params.cacheKey ?? "");
  const portName = String(params.portName ?? "");
  const context = asObject(params.context);
  const kwargs = asObject(params.kwargs) ?? {};
  if (!modulePath || !exportName || !portName || context === null) {
    return { ok: false, error_type: "ValueError", error: "invalid hook port invocation" };
  }
  try {
    const mod = await importModuleAtVersion(modulePath, cacheKey);
    const factory = mod[exportName];
    if (typeof factory !== "function") {
      return { ok: false, error_type: "ValueError", error: "hook adapter factory is unavailable" };
    }
    const produced = asObject(await factory(context));
    const portHandler = produced ? produced[portName] : undefined;
    if (typeof portHandler !== "function") {
      return { ok: false, error_type: "ValueError", error: "hook adapter port is unavailable" };
    }
    const result = await portHandler(kwargs);
    return { ok: true, result, pid: process.pid };
  } catch (error) {
    return {
      ok: false,
      error_type: publicErrorType(error),
      error: boundedErrorMessage(error),
    };
  }
}

async function handleInvoke(params: JsonRecord): Promise<JsonRecord> {
  const modulePath = String(params.modulePath ?? "");
  const exportName = String(params.exportName ?? "");
  const cacheKey = String(params.cacheKey ?? "");
  if (!modulePath || !exportName) {
    return { ok: false, error_type: "ValueError", error: "missing modulePath or exportName" };
  }
  try {
    const mod = await importModuleAtVersion(modulePath, cacheKey);
    const target = mod[exportName];
    if (typeof target !== "function") {
      return { ok: false, error_type: "ValueError", error: `export ${exportName} is not callable` };
    }
    const result = await target(params.payload);
    return { ok: true, result, pid: process.pid };
  } catch (error) {
    return {
      ok: false,
      error_type: publicErrorType(error),
      error: boundedErrorMessage(error),
    };
  }
}

async function handleStandaloneRun(params: JsonRecord): Promise<JsonRecord> {
  const modulePath = String(params.modulePath ?? "");
  const cacheKey = String(params.cacheKey ?? "");
  const args = Array.isArray(params.args) ? params.args.map((item) => String(item)) : [];
  const request = asObject(params.request);
  if (!modulePath || request === null) {
    return { ok: false, error_type: "ValueError", error: "invalid standalone extension request" };
  }
  try {
    const mod = await importModuleAtVersion(modulePath, cacheKey);
    const runner = mod.runStandalone ?? mod.handleExtensionRequest ?? mod.executeRequest;
    if (typeof runner !== "function") {
      return { ok: false, error_type: "RuntimeError", error: "standalone runner export is missing" };
    }
    const providerResult = asObject(await runner(request, args));
    if (providerResult === null) {
      return { ok: false, error_type: "ValueError", error: "response_not_json_object" };
    }
    return { ok: true, provider_result: providerResult, pid: process.pid };
  } catch (error) {
    return {
      ok: false,
      error_type: publicErrorType(error),
      error: boundedErrorMessage(error),
    };
  }
}

async function dispatchRequest(req: IpcRequest): Promise<JsonRecord> {
  const params = asObject(req.params) ?? {};
  switch (req.method) {
    case "ping":
      return { ok: true, pid: process.pid };
    case "doctor":
      return await handleDoctor(params);
    case "view_validator":
      return await handleViewValidator(params);
    case "hook_factory_validate":
      return await handleHookFactoryValidate(params);
    case "hook_port_invoke":
      return await handleHookPortInvoke(params);
    case "invoke":
      return await handleInvoke(params);
    case "standalone_run":
      return await handleStandaloneRun(params);
    default:
      return { ok: false, error_type: "ValueError", error: `unsupported method: ${req.method}` };
  }
}

async function runStdioIpc(): Promise<void> {
  const rl = createInterface({
    input: process.stdin,
    crlfDelay: Infinity,
  });
  for await (const line of rl) {
    const trimmed = line.trim();
    if (!trimmed) {
      continue;
    }
    let parsed: IpcRequest;
    try {
      parsed = JSON.parse(trimmed) as IpcRequest;
    } catch {
      process.stdout.write(
        JSON.stringify({ id: -1, ok: false, error_type: "JSONDecodeError", error: "invalid JSON frame" }) + "\n",
      );
      continue;
    }
    const result = await dispatchRequest(parsed);
    process.stdout.write(JSON.stringify({ id: parsed.id, ...result }) + "\n");
  }
}

async function runCliMode(argv: readonly string[]): Promise<number> {
  const modulePath = argv[0];
  const restArgs = argv.slice(1);
  if (!modulePath) {
    process.stderr.write("LoopX TS extension host failed: ValueError\n");
    return 2;
  }
  if (restArgs.includes("--doctor")) {
    const doctorResult = await handleDoctor({ modulePath, args: restArgs });
    if (doctorResult.ok === true) {
      return 0;
    }
    process.stderr.write(`LoopX TS extension provider failed: ${String(doctorResult.error_type ?? "Error")}\n`);
    return 2;
  }
  let rawInput = "";
  try {
    rawInput = readFileSync(0, "utf-8");
  } catch {
    rawInput = "";
  }
  let requestObj: JsonRecord;
  try {
    const decoded = JSON.parse(rawInput) as unknown;
    const obj = asObject(decoded);
    if (obj === null) {
      process.stderr.write("LoopX TS extension provider failed: ValueError\n");
      return 2;
    }
    requestObj = obj;
  } catch {
    process.stderr.write("LoopX TS extension provider failed: JSONDecodeError\n");
    return 2;
  }
  const runResult = await handleStandaloneRun({
    modulePath,
    args: restArgs,
    request: requestObj,
  });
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
    await runStdioIpc();
    return;
  }
  if (args[0] === "--cli") {
    const exitCode = await runCliMode(args.slice(1));
    process.exitCode = exitCode;
    return;
  }
  process.stderr.write("Usage: ts_extension_host.ts --stdio-ipc | --cli <module.ts> [args...]\n");
  process.exitCode = 2;
}

void main();
