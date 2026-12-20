import assert from 'node:assert/strict';
import { act, type ReactTestRenderer } from 'react-test-renderer';

/** Open a real Popover through its trigger; closed Popovers do not mount their children. */
export async function openPopoverTrigger(ui: ReactTestRenderer, testId: string) {
  const trigger = ui.root.findAllByProps({ 'data-testid': testId })[0];
  assert.ok(trigger, `missing Popover trigger ${testId}`);
  if (trigger.props['aria-expanded'] !== true) {
    await act(async () => { trigger.props.onClick(); });
  }
  return trigger;
}

export async function openStewardPlus(ui: ReactTestRenderer) {
  return openPopoverTrigger(ui, 'steward-plus-btn');
}
