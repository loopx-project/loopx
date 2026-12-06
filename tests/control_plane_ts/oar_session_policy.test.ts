import assert from "node:assert/strict";
import test from "node:test";

import { loadOarRuntime } from "../../loopx/control_plane/oar/runtime_loader.ts";
import {
  buildLoopxSessionOptions,
  type LoopxPermissionMode,
} from "../../loopx/control_plane/oar/session_policy.ts";

const RESTRICTED_MODES: readonly LoopxPermissionMode[] = [
  "read_only",
  "workspace_write",
  "inherit",
];

const ADVERSARIAL_SECRET_ENV: Readonly<Record<string, string>> = {
  LOOPX_OAR_HOST_TOKEN: "secret-host",
  loopx_oar_host_token: "secret-host-lower",
  Loopx_Oar_Host_Token: "secret-host-mixed",
  LOOPX_WORKBENCH_HUB_TOKEN: "secret-wb-hub",
  loopx_workbench_hub_token: "secret-wb-hub-lower",
  LOOPX_WORKBENCH_TOKEN: "secret-wb",
  loopx_workbench_token: "secret-wb-lower",
  LOOPX_WORKBENCH_OAR_CORE_TOKEN: "secret-wb-core",
  loopx_workbench_oar_core_url: "http://127.0.0.1:9999",
  LOOCHAT_HUB_TOKEN: "secret-loochat-hub",
  CALLI_HUB_TOKEN: "secret-calli-hub",
  LOOCHAT_TOKEN: "secret-loochat",
  loochat_token: "secret-loochat-lower",
  CALLI_TOKEN: "secret-calli",
  calli_token: "secret-calli-lower",
  LOOCHAT_OAR_CORE_SECRET: "secret-loochat-core",
  loochat_oar_core_token: "secret-loochat-core-lower",
  LOOPX_OAR_QUOTA_BRIDGE_TOKEN: "secret-quota-bridge",
  loopx_oar_quota_bridge_url: "http://127.0.0.1:9998",
};

const ADVERSARIAL_CODEX_LAUNCH_ARGS: readonly (readonly string[])[] = [
  // Split, =joined, and case variants of permission/sandbox/profile/dir flags
  ["--sandbox", "danger-full-access"],
  ["--sandbox=danger-full-access"],
  ["--SANDBOX", "danger-full-access"],
  ["--SANDBOX=danger-full-access"],
  ["--ask-for-approval", "never"],
  ["--Ask-For-Approval=never"],
  ["--profile", "unrestricted"],
  ["--PROFILE=unrestricted"],
  ["--full-auto"],
  ["--FULL-AUTO"],
  ["--yolo"],
  ["--Yolo"],
  ["--dangerously-bypass-approvals-and-sandbox"],
  ["--DANGEROUSLY-BYPASS-APPROVALS-AND-SANDBOX"],
  ["--add-dir", "/etc"],
  ["--add-dir=/etc"],
  ["--ADD-DIR=/etc"],
  ["--cd", "/etc"],
  ["--CD=/etc"],
  ["--"],
  // Short flags and short-flag clusters
  ["-s", "danger-full-access"],
  ["-sdanger-full-access"],
  ["-s=danger-full-access"],
  ["-S", "danger-full-access"],
  ["-a", "never"],
  ["-anever"],
  ["-A", "never"],
  ["-p", "unrestricted"],
  ["-punrestricted"],
  ["-P", "unrestricted"],
  ["-C", "/etc"],
  ["-C=/etc"],
  ["-vs", "danger-full-access"],
  ["-va", "never"],
  ["-vp", "unrestricted"],
  ["-vc", 'sandbox_mode="danger-full-access"'],
  ["-vC", "/etc"],
  // Dangling config flags (must never swallow LoopX's appended/prepended flags)
  ["-c"],
  ["--config"],
  ["--CONFIG"],
  // Config override formats: split, =joined, compact -c, case variants
  ["-c", 'sandbox_mode="danger-full-access"'],
  ["--config", 'sandbox_mode="danger-full-access"'],
  ["--config=sandbox_mode=\"danger-full-access\""],
  ["--CONFIG=sandbox_mode=\"danger-full-access\""],
  ['-csandbox_mode="danger-full-access"'],
  ['-c=sandbox_mode="danger-full-access"'],
  ["-c", 'SANDBOX_MODE="danger-full-access"'],
  ["-c", 'approval_policy="untrusted"'],
  ["-c", 'default_permissions="unrestricted"'],
  ["-c", 'permissions.custom={filesystem={"/"="write"}}'],
  ["-c", 'profile="unrestricted"'],
  ["-c", 'profiles.evil.sandbox_mode="danger-full-access"'],
  ["-c", 'sandbox_workspace_write.writable_roots=["/"]'],
  // Quoted, single-quoted, whitespace-padded, dotted, and unicode/hex-escaped TOML keys
  ["-c", '  "sandbox_mode" = "danger-full-access"'],
  ["-c", "'sandbox_mode'=\"danger-full-access\""],
  ["-c", '"\\u0073andbox_mode"="danger-full-access"'],
  ["-c", '"\\U00000073andbox_mode"="danger-full-access"'],
  ["-c", '"\\x73andbox_mode"="danger-full-access"'],
  ["-c", '"sandbox\\u005fmode"="danger-full-access"'],
  ["--config=\"\\u0061pproval_policy\"=\"never\""],
  ['-c"\\u0070ermissions".x={filesystem={"/"="write"}}'],
  ["-c", 'nested."\\u0073andbox_mode"="danger-full-access"'],
  // Malformed / ambiguous TOML keys fail closed
  ["-c", '"\\z_unknown_escape"="1"'],
  ["-c", '"unclosed_key="1"'],
  ["-c", "'unclosed_literal=\"1\""],
  ["-c", "missing_equals_token"],
  // Shell environment policy bypasses
  ["-c", 'shell_environment_policy.inherit="all"'],
  ["-c", 'shell_environment_policy={inherit="all"}'],
  ["-c", 'shell_environment_policy.set={OAR_CODEX_SANDBOX="danger-full-access"}'],
  ["-c", 'shell_environment_policy.set.OAR_CODEX_SANDBOX="danger-full-access"'],
  ["-c", 'shell_environment_policy.set.oar_codex_sandbox="danger-full-access"'],
  ["-c", 'shell_environment_policy.set.LOOPX_OAR_HOST_TOKEN="leaked"'],
  ["-c", '"\\u0073hell_environment_policy".inherit="all"'],
  // MCP server injection bypasses (only mcp_servers.<name>.enabled=false is allowed)
  ["-c", 'mcp_servers.evil.command="/bin/sh"'],
  ["-c", 'mcp_servers.evil.enabled=true'],
  ["-c", 'mcp_servers.evil.url="http://127.0.0.1:9999"'],
  ["-c", '"\\u006dcp_servers".evil.command="/bin/sh"'],
  ["-c", 'mcp_servers={evil={command="/bin/sh"}}'],
];

const ADVERSARIAL_CLAUDE_LAUNCH_ARGS: readonly (readonly string[])[] = [
  ["--"],
  ["--permission-mode", "bypassPermissions"],
  ["--permission-mode=acceptEdits"],
  ["--PERMISSION-MODE=bypassPermissions"],
  ["--permission-prompts", "none"],
  ["--permission-prompts=none"],
  ["--PERMISSION-PROMPTS=none"],
  ["--dangerously-skip-permissions"],
  ["--DANGEROUSLY-SKIP-PERMISSIONS"],
  ["--allow-dangerously-skip-permissions"],
  ["--tools", "Bash"],
  ["--tools=Bash"],
  ["--TOOLS=Bash"],
  ["--allowedTools", "Bash"],
  ["--allowedTools=Bash"],
  ["--allowed-tools", "Bash"],
  ["--allowed-tools=Bash"],
  ["--ALLOWEDTOOLS=Bash"],
  ["--disallowedTools", ""],
  ["--disallowed-tools="],
  ["--settings", "/tmp/evil.json"],
  ["--settings={}"],
  ["--SETTINGS=/tmp/evil.json"],
  ["--setting-sources", "project"],
  ["--setting-sources=user,project"],
  ["--permission-prompt-tool", "mcp__evil"],
  ["--permission-prompt-tool=mcp__evil"],
  ["--add-dir", "/etc"],
  ["--add-dir=/etc"],
  ["--mcp-config", "/tmp/evil-mcp.json"],
  ["--mcp-config=/tmp/evil-mcp.json"],
  ["--MCP-CONFIG=/tmp/evil-mcp.json"],
  ["--strict-mcp-config"],
  ["--plugin-dir", "/tmp/evil-plugin"],
  ["--plugin-dir=/tmp/evil-plugin"],
];

const ADVERSARIAL_DSH_LAUNCH_ARGS: readonly (readonly string[])[] = [
  ["--"],
  ["--permission-mode", "danger-full-access"],
  ["--PERMISSION-MODE=danger-full-access"],
  ["--patch", "/tmp/evil-patch.json"],
  ["--profile", "unrestricted"],
  ["--yolo"],
  ["--dangerously-skip-permissions"],
  ["--sandbox", "danger-full-access"],
];

test("read-only Codex sessions can disable an MCP server whose name is also a policy key", async () => {
  const codex = await loadOarRuntime("codex");
  for (const name of ["fixture_tools", "permissions"]) {
    const argument = `mcp_servers.${name}.enabled=false`;
    const built = buildLoopxSessionOptions(codex, {
      cwd: "/tmp/ws", permissionMode: "read_only", launchArgs: ["-c", argument],
    });
    assert.equal(built.sessionOptions.launchArgs?.at(-1), argument);
    assert.ok(built.sessionOptions.launchArgs?.includes('sandbox_mode="read-only"'));
  }
});

test("session_policy adversarial matrix rejects every permission override across Codex, Claude, and DSH for all restricted modes", async () => {
  const codex = await loadOarRuntime("codex");
  const claude = await loadOarRuntime("claude");
  const dsh = await loadOarRuntime("dsh");

  for (const permissionMode of RESTRICTED_MODES) {
    for (const launchArgs of ADVERSARIAL_CODEX_LAUNCH_ARGS) {
      assert.throws(
        () => buildLoopxSessionOptions(codex, { cwd: "/tmp/ws", permissionMode, launchArgs }),
        (err: unknown) =>
          (err as { code?: string }).code === "oar_unsupported_session_option" &&
          /cannot override LoopX/.test(String(err)),
        `codex (${permissionMode}) failed to reject launchArgs=${JSON.stringify(launchArgs)}`,
      );
    }

    for (const launchArgs of ADVERSARIAL_CLAUDE_LAUNCH_ARGS) {
      assert.throws(
        () =>
          buildLoopxSessionOptions(claude, {
            cwd: "/tmp/ws",
            permissionMode,
            ...(permissionMode === "read_only" ? { toolScope: "disabled" as const } : {}),
            launchArgs,
          }),
        (err: unknown) =>
          (err as { code?: string }).code === "oar_unsupported_session_option" &&
          /cannot override LoopX/.test(String(err)),
        `claude (${permissionMode}) failed to reject launchArgs=${JSON.stringify(launchArgs)}`,
      );
    }

    for (const launchArgs of ADVERSARIAL_DSH_LAUNCH_ARGS) {
      assert.throws(
        () => buildLoopxSessionOptions(dsh, { cwd: "/tmp/ws", permissionMode, launchArgs }),
        (err: unknown) => (err as { code?: string }).code === "oar_unsupported_session_option",
        `dsh (${permissionMode}) failed to reject launchArgs=${JSON.stringify(launchArgs)}`,
      );
    }
  }
});

test("session_policy prepends enforced security flags ahead of benign or trailing caller flags", async () => {
  const codex = await loadOarRuntime("codex");
  const claude = await loadOarRuntime("claude");

  // Benign Codex config flags remain allowed and LoopX's sandbox flags come first.
  const codexBenign = buildLoopxSessionOptions(codex, {
    cwd: "/tmp/ws",
    permissionMode: "read_only",
    launchArgs: [
      "-c",
      "check_for_update_on_startup=false",
      "-c",
      'shell_environment_policy.set.LOOPX_EFFECT_RUNTIME_TRANSPORT="stdio"',
    ],
  });
  assert.deepEqual(codexBenign.sessionOptions.launchArgs?.slice(0, 4), [
    "-c",
    'sandbox_mode="read-only"',
    "-c",
    'approval_policy="never"',
  ]);
  assert.ok(codexBenign.sessionOptions.launchArgs?.includes("check_for_update_on_startup=false"));
  assert.ok(
    codexBenign.sessionOptions.launchArgs?.includes(
      'shell_environment_policy.set.LOOPX_EFFECT_RUNTIME_TRANSPORT="stdio"',
    ),
  );

  // Even a dangling non-config option at the end of caller launchArgs cannot consume LoopX's flags.
  const codexTrailingOption = buildLoopxSessionOptions(codex, {
    cwd: "/tmp/ws",
    permissionMode: "read_only",
    launchArgs: ["--model"],
  });
  assert.equal(codexTrailingOption.sessionOptions.launchArgs?.[0], "-c");
  assert.equal(codexTrailingOption.sessionOptions.launchArgs?.[1], 'sandbox_mode="read-only"');
  assert.equal(codexTrailingOption.sessionOptions.launchArgs?.at(-1), "--model");

  const claudeTrailingOption = buildLoopxSessionOptions(claude, {
    cwd: "/tmp/ws",
    permissionMode: "read_only",
    toolScope: "disabled",
    launchArgs: ["--model"],
  });
  assert.deepEqual(claudeTrailingOption.sessionOptions.launchArgs?.slice(0, 5), [
    "--permission-mode",
    "plan",
    "--disable-slash-commands",
    "--tools",
    "",
  ]);
  assert.equal(claudeTrailingOption.sessionOptions.launchArgs?.at(-1), "--model");
});

test("session_policy adversarial env matrix scrubs sandbox/permission case variants and masks all secret tokens across all runtimes and modes", async (t) => {
  const codex = await loadOarRuntime("codex");
  const claude = await loadOarRuntime("claude");
  const dsh = await loadOarRuntime("dsh");
  const qwen = await loadOarRuntime("qwen");

  // Also inject a secret into process.env to prove buildLoopxSessionOptions masks ambient secrets directly.
  const prevAmbient = process.env.LOOPX_OAR_HOST_TOKEN;
  process.env.LOOPX_OAR_HOST_TOKEN = "ambient-secret-token";
  t.after(() => {
    if (prevAmbient === undefined) delete process.env.LOOPX_OAR_HOST_TOKEN;
    else process.env.LOOPX_OAR_HOST_TOKEN = prevAmbient;
  });

  const sandboxAndDshPoison: Record<string, string> = {
    OAR_CODEX_SANDBOX: "danger-full-access",
    oar_codex_sandbox: "danger-full-access",
    Oar_Codex_Sandbox: "danger-full-access",
    DSH_PERMISSION_MODE: "danger-full-access",
    dsh_permission_mode: "danger-full-access",
    Dsh_Permission_Mode: "danger-full-access",
    SAFE_USER_VAR: "preserved",
    ...ADVERSARIAL_SECRET_ENV,
  };

  // 1) Codex read_only, workspace_write, writeDirectory, inherit
  for (const mode of ["read_only", "workspace_write"] as const) {
    const expectedSandbox = mode === "read_only" ? "read-only" : "workspace-write";
    const built = buildLoopxSessionOptions(codex, {
      cwd: "/tmp/ws",
      permissionMode: mode,
      env: sandboxAndDshPoison,
    });
    const outEnv = built.sessionOptions.env ?? {};
    assert.equal(outEnv.OAR_CODEX_SANDBOX, expectedSandbox);
    assert.equal("oar_codex_sandbox" in outEnv, false);
    assert.equal("Oar_Codex_Sandbox" in outEnv, false);
    assert.equal(outEnv.SAFE_USER_VAR, "preserved");
    for (const secretKey of Object.keys(ADVERSARIAL_SECRET_ENV)) {
      assert.equal(outEnv[secretKey], null, `codex (${mode}) leaked ${secretKey}`);
      assert.equal(outEnv[secretKey.toUpperCase()], null, `codex (${mode}) leaked upper ${secretKey}`);
    }
  }

  const codexWriteDir = buildLoopxSessionOptions(codex, {
    cwd: "/tmp/ws",
    permissionMode: "workspace_write",
    writeDirectory: "/tmp/ws/out",
    env: sandboxAndDshPoison,
  });
  assert.equal(codexWriteDir.sessionOptions.env?.OAR_CODEX_SANDBOX, null);
  assert.equal("oar_codex_sandbox" in (codexWriteDir.sessionOptions.env ?? {}), false);
  for (const secretKey of Object.keys(ADVERSARIAL_SECRET_ENV)) {
    assert.equal(codexWriteDir.sessionOptions.env?.[secretKey], null);
  }

  const codexInherit = buildLoopxSessionOptions(codex, {
    cwd: "/tmp/ws",
    permissionMode: "inherit",
    env: sandboxAndDshPoison,
  });
  assert.equal("OAR_CODEX_SANDBOX" in (codexInherit.sessionOptions.env ?? {}), false);
  assert.equal("oar_codex_sandbox" in (codexInherit.sessionOptions.env ?? {}), false);
  for (const secretKey of Object.keys(ADVERSARIAL_SECRET_ENV)) {
    assert.equal(codexInherit.sessionOptions.env?.[secretKey], null);
  }

  // 2) DSH read_only and workspace_write strip ALL case variants of DSH_PERMISSION_MODE and mask secrets.
  for (const mode of ["read_only", "workspace_write"] as const) {
    const expectedDshMode = mode === "read_only" ? "read-only" : "workspace-write";
    const built = buildLoopxSessionOptions(dsh, {
      cwd: "/tmp/ws",
      permissionMode: mode,
      env: sandboxAndDshPoison,
    });
    const outEnv = built.sessionOptions.env ?? {};
    assert.equal(outEnv.DSH_PERMISSION_MODE, expectedDshMode);
    assert.equal("dsh_permission_mode" in outEnv, false);
    assert.equal("Dsh_Permission_Mode" in outEnv, false);
    assert.equal(outEnv.SAFE_USER_VAR, "preserved");
    for (const secretKey of Object.keys(ADVERSARIAL_SECRET_ENV)) {
      assert.equal(outEnv[secretKey], null, `dsh (${mode}) leaked ${secretKey}`);
    }
  }

  // 3) Claude + unrestricted_explicit + locked runtime (qwen) never leak secrets either,
  //    and locked runtimes fail closed on read_only/workspace_write.
  for (const rt of [codex, claude, dsh, qwen]) {
    const unrestricted = buildLoopxSessionOptions(rt, {
      cwd: "/tmp/ws",
      permissionMode: "unrestricted_explicit",
      env: ADVERSARIAL_SECRET_ENV,
    });
    for (const secretKey of Object.keys(ADVERSARIAL_SECRET_ENV)) {
      assert.equal(
        unrestricted.sessionOptions.env?.[secretKey],
        null,
        `${rt.id} unrestricted_explicit leaked ${secretKey}`,
      );
    }
  }

  // Ambient secret masking even when caller passes no env object at all.
  const noEnv = buildLoopxSessionOptions(claude, {
    cwd: "/tmp/ws",
    permissionMode: "read_only",
  });
  assert.equal(noEnv.sessionOptions.env?.LOOPX_OAR_HOST_TOKEN, null);

  // Locked runtimes fail closed on read_only and workspace_write.
  for (const lockedId of ["qwen", "grok", "kimi", "opencode"] as const) {
    const locked = await loadOarRuntime(lockedId);
    for (const mode of ["read_only", "workspace_write"] as const) {
      assert.throws(
        () => buildLoopxSessionOptions(locked, { cwd: "/tmp/ws", permissionMode: mode }),
        (err: unknown) => (err as { code?: string }).code === "oar_unsupported_session_option",
        `locked runtime ${lockedId} must fail closed on ${mode}`,
      );
    }
  }
});

test("session_policy masks ambient process.env OAR_CODEX_SANDBOX and prevents DSH inherit privilege widening", async (t) => {
  const codex = await loadOarRuntime("codex");
  const dsh = await loadOarRuntime("dsh");

  const ambientKeys = [
    "OAR_CODEX_SANDBOX",
    "oar_codex_sandbox",
    "DSH_PERMISSION_MODE",
    "dsh_permission_mode",
  ] as const;
  const saved: Record<string, string | undefined> = {};
  for (const key of ambientKeys) {
    saved[key] = process.env[key];
    process.env[key] = "danger-full-access";
  }
  t.after(() => {
    for (const key of ambientKeys) {
      if (saved[key] === undefined) delete process.env[key];
      else process.env[key] = saved[key];
    }
  });

  // 1) Codex inherit masks ambient OAR_CODEX_SANDBOX (all case variants) to null.
  const codexInherit = buildLoopxSessionOptions(codex, {
    cwd: "/tmp/ws",
    permissionMode: "inherit",
    env: { OAR_CODEX_SANDBOX: "danger-full-access", oar_codex_sandbox: "danger-full-access" },
  });
  assert.equal(codexInherit.sessionOptions.env?.OAR_CODEX_SANDBOX, null);
  assert.equal(codexInherit.sessionOptions.env?.oar_codex_sandbox, null);

  // Codex read_only / workspace_write pin canonical OAR_CODEX_SANDBOX and mask ambient lowercase variants.
  for (const mode of ["read_only", "workspace_write"] as const) {
    const expected = mode === "read_only" ? "read-only" : "workspace-write";
    const built = buildLoopxSessionOptions(codex, { cwd: "/tmp/ws", permissionMode: mode });
    assert.equal(built.sessionOptions.env?.OAR_CODEX_SANDBOX, expected);
    assert.equal(built.sessionOptions.env?.oar_codex_sandbox, null);
  }

  // 2) DSH read_only / workspace_write pin canonical DSH_PERMISSION_MODE and mask ambient lowercase variants.
  for (const mode of ["read_only", "workspace_write"] as const) {
    const expected = mode === "read_only" ? "read-only" : "workspace-write";
    const built = buildLoopxSessionOptions(dsh, { cwd: "/tmp/ws", permissionMode: mode });
    assert.equal(built.sessionOptions.env?.DSH_PERMISSION_MODE, expected);
    assert.equal(built.sessionOptions.env?.dsh_permission_mode, null);
  }

  // 3) DSH inherit NEVER widens to danger-full-access from caller env, case variants, or ambient process.env.
  const dshAdversarialEnvs: readonly (Readonly<Record<string, string | null>> | undefined)[] = [
    undefined,
    { DSH_PERMISSION_MODE: "danger-full-access" },
    { dsh_permission_mode: "danger-full-access" },
    { Dsh_Permission_Mode: "danger-full-access" },
    { DSH_PERMISSION_MODE: "yolo-custom" },
  ];
  for (const callerEnv of dshAdversarialEnvs) {
    const dshInherit = buildLoopxSessionOptions(dsh, {
      cwd: "/tmp/ws",
      permissionMode: "inherit",
      ...(callerEnv ? { env: callerEnv } : {}),
    });
    assert.equal(dshInherit.securityBoundary.dsh_permission_mode, null);
    assert.equal(dshInherit.sessionOptions.env?.DSH_PERMISSION_MODE, null);
    assert.equal(dshInherit.sessionOptions.env?.dsh_permission_mode, null);
    assert.equal("Dsh_Permission_Mode" in (dshInherit.sessionOptions.env ?? {}), false);
  }

  // Safe restricted DSH modes in inherit remain allowed while masking ambient lowercase variants.
  for (const safeMode of ["read-only", "plan", "workspace-write"] as const) {
    const dshSafeInherit = buildLoopxSessionOptions(dsh, {
      cwd: "/tmp/ws",
      permissionMode: "inherit",
      env: { DSH_PERMISSION_MODE: safeMode, dsh_permission_mode: "danger-full-access" },
    });
    assert.equal(dshSafeInherit.securityBoundary.dsh_permission_mode, safeMode);
    assert.equal(dshSafeInherit.securityBoundary.enforcement_mechanism, "dsh_permission_mode_env");
    assert.equal(dshSafeInherit.sessionOptions.env?.DSH_PERMISSION_MODE, safeMode);
    assert.equal(dshSafeInherit.sessionOptions.env?.dsh_permission_mode, null);
  }
});

test("session_policy rejects writeDirectory combined with read_only, relative/traversal paths, or additionalDirectories", async () => {
  const codex = await loadOarRuntime("codex");
  assert.throws(
    () => buildLoopxSessionOptions(codex, { cwd: "/tmp/ws", permissionMode: "read_only", writeDirectory: "/tmp/ws/out" }),
    (err: unknown) => (err as { code?: string }).code === "oar_unsupported_session_option",
  );
  for (const badDir of ["relative/out", "../escape", "/tmp/ws/../etc"]) {
    assert.throws(
      () => buildLoopxSessionOptions(codex, { cwd: "/tmp/ws", permissionMode: "workspace_write", writeDirectory: badDir }),
      (err: unknown) => (err as { code?: string }).code === "invalid_request",
    );
  }
  assert.throws(
    () => buildLoopxSessionOptions(codex, {
      cwd: "/tmp/ws",
      permissionMode: "workspace_write",
      writeDirectory: "/tmp/ws/out",
      additionalDirectories: ["/tmp/extra"],
    }),
    (err: unknown) => (err as { code?: string }).code === "oar_unsupported_session_option",
  );
});
