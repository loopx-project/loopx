export type ButtonLayoutMode = 'horizontal' | 'vertical' | 'row_split';
export type TableLayoutMode = 'native_table' | 'kv_cards' | 'wide_fallback';

export interface AdaptiveButtonSpec {
  label?: string;
  description?: string;
}

export interface TableColumnSpec {
  name: string;
  display_name: string;
  data_type?: 'text' | 'number' | 'markdown' | 'options';
  width?: string;
  horizontal_align?: 'left' | 'center' | 'right';
}

export interface TableSpecInput {
  title?: string;
  columns: TableColumnSpec[];
  rows: Array<Record<string, unknown>>;
  page_size?: number;
  row_height?: 'low' | 'medium' | 'high';
  mode?: 'auto' | TableLayoutMode;
}

export declare const HORIZONTAL_BUTTON_MAX_COUNT: number;
export declare const HORIZONTAL_BUTTON_MAX_VISUAL_WIDTH: number;
export declare const MOBILE_BUTTON_MAX_VISUAL_WIDTH: number;
export declare const NATIVE_TABLE_MAX_COLUMNS: number;
export declare const NATIVE_TABLE_MAX_CELL_VISUAL_WIDTH: number;

export declare function measureVisualWidth(text: unknown): number;
export declare function resolveButtonLayoutMode(options: readonly AdaptiveButtonSpec[]): ButtonLayoutMode;
export declare function normalizeDecisionRequest(input: unknown): Record<string, unknown>;
export declare function validateDecisionRequest(input: unknown): unknown;
export declare function assertValidDecisionRequest(input: unknown): Record<string, unknown>;
export declare function renderDecisionCard(request: unknown, options?: { notice?: string }): Record<string, unknown>;
export declare function renderDecisionControls(request: unknown): Array<Record<string, unknown>>;
export declare function normalizeTableSpec(input: TableSpecInput): Record<string, unknown>;
export declare function resolveTableLayoutMode(tableSpec: TableSpecInput): TableLayoutMode;
export declare function renderTableElements(tableSpec: TableSpecInput): Array<Record<string, unknown>>;
export declare function renderTableCard(
  tableSpec: TableSpecInput,
  options?: { title?: string; subtitle?: string; header_template?: string },
): Record<string, unknown>;
