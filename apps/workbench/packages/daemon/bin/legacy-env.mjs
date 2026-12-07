// Accepts the LOOCHAT_*, CALLI_*, LIMI_* and RAH_* names from before the rename to LoopX Workbench,
// the way the daemon does (adoptLegacyEnv in src/config.ts). Imported first, so the other modules see the new names.
const renamed = { LIMI_SOCKET: 'LOOPX_WORKBENCH_TEAM_SOCKET', LIMI_KEY: 'LOOPX_WORKBENCH_TEAM_KEY' };
const prefixes = ['LOOCHAT_', 'CALLI_', 'LIMI_', 'RAH_'];
const entries = Object.entries(process.env);
for (const prefix of prefixes) {
  for (const [key, value] of entries) {
    if (!key.startsWith(prefix)) continue;
    const name = renamed[key] ?? `LOOPX_WORKBENCH_${key.slice(prefix.length)}`;
    if (value !== undefined && process.env[name] === undefined) process.env[name] = value;
  }
}
