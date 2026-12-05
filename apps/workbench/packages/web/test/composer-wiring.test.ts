import assert from 'node:assert/strict';
import { test } from 'node:test';
import { readFileSync } from 'node:fs';

// The composer's controls live inside the box again, as they did before the footer strip: the
// strip under the box hid the model picker behind a 502 on a phone and put a silent handover where
// a model switch was meant. This reads the wiring so a later change cannot quietly bring it back.
const app = readFileSync(new URL('../src/App.tsx', import.meta.url), 'utf8');
const surface = readFileSync(new URL('../src/workbench-surface.css', import.meta.url), 'utf8');
const composerBlock = (() => {
  const start = app.indexOf('        /> : <Composer\n');
  assert.ok(start > 0, 'the Composer is rendered');
  const end = app.indexOf('\n        />}', start);
  assert.ok(end > start, 'the Composer element closes');
  return app.slice(start, end);
})();

test('the composer shows its controls inside the box for a new conversation and a new loop alike', () => {
  assert.match(composerBlock, /\n\s+header=\{header\}/, 'the in-box strip (agent, folder, machine, worktree) is back for every draft');
  assert.doesNotMatch(composerBlock, /header=\{draftMain \? null : header\}/, 'a new loop gets the same strip as a plain new conversation');
  assert.match(composerBlock, /\n\s+left=\{draftTeam \|\| controller\.turn \? undefined : left\}/, 'the in-box bottom-left controls stay');
  assert.match(composerBlock, /\n\s+right=\{draftTeam \|\| controller\.turn \? undefined : right\}/, 'the usage meter and the model picker stay at the box\'s bottom right');
  assert.match(app, /const right = <ModelPicker \{\.\.\.modelPickerProps\} \/>;/, 'the model picker changes the model in place');
});

test('nothing sits under the composer any more, and no agent picker can start a handover on its own', () => {
  assert.doesNotMatch(app, /wb-composer-foot/, 'no footer strip under the box');
  assert.doesNotMatch(app, /LoopComposerFooter|ComposerOptionsPopover/, 'the footer strip components are gone from the app');
  assert.doesNotMatch(app, /footerModelSlot|footerMode/, 'no footer-only model picker');
  const forkCalls = [...app.matchAll(/threadActions\.forkContinue\(/g)].length;
  assert.equal(forkCalls, 2, 'only the two usage-exhausted takeover paths fork a conversation onwards');
  assert.match(app, /takeover=\{!controller\.turn && outOfPlan[\s\S]{0,200}threadActions\.forkContinue\(/, 'one is the takeover named in the box, confirmed by sending');
  assert.match(app, /takeover=\{!controller\.turn && outOfPlan \? \{[\s\S]{0,300}threadActions\.forkContinue\(selected, takeoverChoice\)/, 'the other is the takeover card\'s own button');
  assert.doesNotMatch(app, /onChange=\{\(nextAgent\)[\s\S]{0,200}forkContinue/, 'no picker switches agents by forking the conversation');
});

test('the phone keeps the unfocused pill whole and the viewport is followed on window resize', () => {
  assert.match(app, /window\.addEventListener\('resize', apply\);/, 'window resize re-reads the visual viewport');
  assert.match(app, /window\.removeEventListener\('resize', apply\);/, 'and is removed again');
  assert.doesNotMatch(surface, /\.composer-slot:has\(> \.wb-composer-foot\)/, 'the composer keeps its safe-area padding');
  assert.match(surface, /\.composer-box:not\(\.collapsed\) \{\n  border-radius: 16px !important;\n\}/, 'only the open box gets the rounded corners');
  assert.match(surface, /\.composer-box\.collapsed \{\n  border-radius: var\(--radius-pill\) !important;/, 'the unfocused pill keeps its own radius');
  assert.match(surface, /\.composer-slot::after \{\n  display: none !important;\n\}/, 'no gradient layer under the box on a phone');
  assert.match(surface, /@media \(max-height: 580px\) \{[\s\S]*\.loop-starter-card \{\n    height: 36px;/, 'a short viewport tightens the new-loop page');
});
