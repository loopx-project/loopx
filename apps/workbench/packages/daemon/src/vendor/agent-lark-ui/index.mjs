// Barrel re-exporting the agent-lark-ui pure render/protocol layer LoopX
// Workbench consumes. Source: agent-lark-ui v0.7.0
// (https://github.com/JustinIanAI/agent-lark-ui). See package.json for pinned source.
// The standalone HITL decision-protocol renderer is trimmed: Workbench emits its own
// native callback values and never renders agent_hitl_v1 DecisionRequests.
export {
  HORIZONTAL_BUTTON_MAX_COUNT,
  HORIZONTAL_BUTTON_MAX_VISUAL_WIDTH,
  MOBILE_BUTTON_MAX_VISUAL_WIDTH,
  measureVisualWidth,
  resolveButtonLayoutMode,
} from './hitl-card.mjs';
export {
  NATIVE_TABLE_MAX_CELL_VISUAL_WIDTH,
  NATIVE_TABLE_MAX_COLUMNS,
  normalizeTableSpec,
  renderTableElements,
  resolveTableLayoutMode,
} from './table-card.mjs';
