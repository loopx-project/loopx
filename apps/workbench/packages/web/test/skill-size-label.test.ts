import { test } from 'node:test';
import assert from 'node:assert/strict';
import { skillSizeLabel } from '../src/components/SkillsPage';

test('a skill size that rounds up to 1024 KB reads as megabytes', () => {
  assert.equal(skillSizeLabel(1024 * 1024 - 100), '1.0 MB');
  assert.equal(skillSizeLabel(1024 * 1023.5), '1.0 MB');
});

test('skill sizes clear of a unit boundary read as before', () => {
  assert.equal(skillSizeLabel(0), '0 B');
  assert.equal(skillSizeLabel(1023), '1023 B');
  assert.equal(skillSizeLabel(1024), '1 KB');
  assert.equal(skillSizeLabel(1500), '1 KB');
  assert.equal(skillSizeLabel(1024 * 1023.4), '1023 KB');
  assert.equal(skillSizeLabel(1024 * 1024), '1.0 MB');
  assert.equal(skillSizeLabel(5.5 * 1024 * 1024), '5.5 MB');
});
