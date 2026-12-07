const { run } = require('@tauri-apps/cli');

const args = process.argv.slice(2);
const separator = args.indexOf('--');
const tauriArgs = separator === -1 ? args : args.slice(0, separator);
// The short target option can be grouped with the debug and verbose flags.
const hasTarget = tauriArgs.some(arg => arg === '--target' || arg.startsWith('--target=') || /^-[dv]*t/.test(arg));
const target = process.env.TAURI_ENV_TARGET_TRIPLE?.trim() || process.env.CARGO_BUILD_TARGET?.trim();

// Tauri supplies the resolved target to beforeBuildCommand. Make an environment
// default explicit to Tauri as well as Cargo, keeping command-line targets first.
if (target && !hasTarget) args.unshift('--target', target);
run(['build', ...args]).catch(error => {
  console.error(error.message);
  process.exitCode = 1;
});
