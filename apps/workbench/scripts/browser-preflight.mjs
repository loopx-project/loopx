// A headless Chrome still registers with macOS before Playwright can connect.
// Probe from a short-lived child that inherits the test worker's sandbox. No
// browser, user profile or GUI framework is involved in the lookup.
import { spawnSync } from 'node:child_process';

const lookup = `
import ctypes as c
lib = c.CDLL(None)
port = c.c_uint.in_dll(lib, 'bootstrap_port')
for service in (b'com.apple.windowserver.active', b'com.apple.coreservices.launchservicesd'):
    if lib.bootstrap_look_up(port, service, c.byref(c.c_uint())) != 0:
        print(service.decode())
        break
else:
    print('ok')
`;

export function browserTestBlocker(platform = process.platform, run = spawnSync) {
  if (platform !== 'darwin') return false;
  const result = run('python3', ['-I', '-S', '-c', lookup], { encoding: 'utf8', timeout: 3000 });
  const output = result.stdout?.trim();
  if (result.error || result.status !== 0 || !['ok', 'com.apple.windowserver.active', 'com.apple.coreservices.launchservicesd'].includes(output)) {
    throw new Error('Cannot check macOS browser services. Verify Python 3 and run the browser tests in a GUI session.');
  }
  if (output === 'ok') return false;
  return `macOS service ${output} unavailable. Run browser tests in an authorized GUI session.`;
}
