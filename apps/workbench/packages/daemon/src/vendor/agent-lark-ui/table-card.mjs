/**
 * Three-tier adaptive Feishu/Lark Card 2.0 table renderer.
 *
 * `TableSpec` is validated fail-closed (unknown fields rejected) and resolved
 * into one of three layouts so tables stay readable on both Desktop and Mobile:
 *
 *   - `native_table`  ≤ 5 columns and every cell ≤ 32 visual units with no
 *                     newline → authentic Card 2.0 `table` element.
 *   - `kv_cards`      ≤ 5 columns but some cell is long/newline → per-row
 *                     markdown blocks (zero horizontal scroll, zero truncation).
 *   - `wide_fallback` > 5 columns → optional zoomable `img` + metadata note,
 *                     or an honest notice followed by full kv_cards blocks.
 *
 * Pure functions only: no I/O, no credentials.
 */

import { buildImageElement, measureVisualWidth } from './hitl-card.mjs';

export const NATIVE_TABLE_MAX_COLUMNS = 5;
export const NATIVE_TABLE_MAX_CELL_VISUAL_WIDTH = 32;
export const TABLE_MODES = Object.freeze([
  'auto',
  'native_table',
  'kv_cards',
  'wide_fallback',
]);
export const TABLE_DATA_TYPES = Object.freeze([
  'text',
  'number',
  'markdown',
  'options',
]);
export const TABLE_ROW_HEIGHTS = Object.freeze(['low', 'medium', 'high']);
export const TABLE_ALIGNMENTS = Object.freeze(['left', 'center', 'right']);
export const TABLE_OPTION_COLORS = Object.freeze([
  'blue',
  'green',
  'orange',
  'red',
  'purple',
  'grey',
  'turquoise',
  'indigo',
  'wathet',
  'yellow',
  'carmine',
  'violet',
  'lime',
]);

const DEFAULT_PAGE_SIZE = 5;
const MIN_PAGE_SIZE = 1;
const MAX_PAGE_SIZE = 10;
const DEFAULT_ROW_HEIGHT = 'low';
const DEFAULT_MODE = 'auto';
const DEFAULT_DATA_TYPE = 'text';
const DEFAULT_OPTION_COLOR = 'blue';
const MAX_TITLE_LENGTH = 200;
const MAX_COLUMN_NAME_LENGTH = 64;
const MAX_DISPLAY_NAME_LENGTH = 200;
const MAX_COLUMN_WIDTH_LENGTH = 32;
const MAX_PILL_TEXT_LENGTH = 200;
const MAX_CELL_TEXT_LENGTH = 10_000;
const MAX_IMAGE_KEY_LENGTH = 256;
const MAX_IMAGE_ALT_LENGTH = 200;

const TABLE_FIELDS = Object.freeze([
  'title',
  'columns',
  'rows',
  'page_size',
  'row_height',
  'mode',
  'wide_image',
]);
const COLUMN_FIELDS = Object.freeze([
  'name',
  'display_name',
  'data_type',
  'width',
  'horizontal_align',
]);
const PILL_FIELDS = Object.freeze(['text', 'color']);
const WIDE_IMAGE_FIELDS = Object.freeze(['img_key', 'alt']);

const CONTROL_CHAR_RE = /[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f-\u009f]/;
const IMAGE_KEY_RE = /^img_[A-Za-z0-9._-]{1,252}$/;

const HEADER_TEMPLATES = Object.freeze([
  'blue',
  'wathet',
  'turquoise',
  'green',
  'yellow',
  'orange',
  'red',
  'carmine',
  'violet',
  'purple',
  'indigo',
  'grey',
]);

export class TableSpecError extends Error {
  /**
   * @param {{code: string, path: string, message: string}[]} errors
   */
  constructor(errors) {
    super(
      `TableSpec validation failed: ${errors
        .map((entry) => `${entry.code}@${entry.path}`)
        .join(', ')}`,
    );
    this.name = 'TableSpecError';
    this.errors = errors;
  }
}

function isPlainObject(value) {
  return (
    typeof value === 'object' &&
    value !== null &&
    !Array.isArray(value) &&
    Object.getPrototypeOf(value) === Object.prototype
  );
}

function issue(code, path, message) {
  return { code, path, message };
}

function checkString(errors, value, path, { max, allowEmpty = false } = {}) {
  if (typeof value !== 'string') {
    errors.push(issue('INVALID_TYPE', path, 'must be a string'));
    return false;
  }
  if (!allowEmpty && value.trim() === '') {
    errors.push(issue('INVALID_CONTENT', path, 'must not be blank'));
    return false;
  }
  if (max && value.length > max) {
    errors.push(issue('INVALID_LENGTH', path, `must be at most ${max} characters`));
    return false;
  }
  if (CONTROL_CHAR_RE.test(value)) {
    errors.push(issue('INVALID_CONTENT', path, 'must not contain control characters'));
    return false;
  }
  return true;
}

function validateWideImage(errors, value) {
  if (!isPlainObject(value)) {
    errors.push(issue('INVALID_TYPE', '$.wide_image', 'must be an object'));
    return null;
  }
  for (const key of Object.keys(value)) {
    if (!WIDE_IMAGE_FIELDS.includes(key)) {
      errors.push(
        issue(
          'UNKNOWN_FIELD',
          `$.wide_image.${key}`,
          'is not part of TableSpec.wide_image',
        ),
      );
    }
  }
  const entry = {};
  if (!('img_key' in value)) {
    errors.push(issue('MISSING_FIELD', '$.wide_image.img_key', 'is required'));
  } else {
    const valid = checkString(errors, value.img_key, '$.wide_image.img_key', {
      max: MAX_IMAGE_KEY_LENGTH,
    });
    if (
      valid &&
      (!IMAGE_KEY_RE.test(value.img_key) || value.img_key.includes('..'))
    ) {
      errors.push(
        issue(
          'INVALID_IMAGE_KEY',
          '$.wide_image.img_key',
          'must start with "img_" and contain only [A-Za-z0-9._-] (no "..")',
        ),
      );
    }
    entry.img_key = value.img_key;
  }
  if (value.alt !== undefined) {
    const altValue = typeof value.alt === 'string' ? value.alt.trim() : value.alt;
    if (
      checkString(errors, altValue, '$.wide_image.alt', {
        max: MAX_IMAGE_ALT_LENGTH,
      })
    ) {
      entry.alt = altValue;
    }
  }
  return entry;
}

function normalizePill(errors, value, path) {
  if (!isPlainObject(value)) {
    errors.push(issue('INVALID_TYPE', path, 'must be an option pill object'));
    return null;
  }
  for (const key of Object.keys(value)) {
    if (!PILL_FIELDS.includes(key)) {
      errors.push(
        issue('UNKNOWN_FIELD', `${path}.${key}`, 'is not part of an option pill'),
      );
    }
  }
  let text;
  if (!('text' in value)) {
    errors.push(issue('MISSING_FIELD', `${path}.text`, 'is required'));
  } else if (typeof value.text !== 'string') {
    errors.push(issue('INVALID_TYPE', `${path}.text`, 'must be a string'));
  } else {
    const trimmed = value.text.trim();
    if (trimmed === '') {
      errors.push(issue('INVALID_CONTENT', `${path}.text`, 'must not be blank'));
    } else if (trimmed.length > MAX_PILL_TEXT_LENGTH) {
      errors.push(
        issue(
          'INVALID_LENGTH',
          `${path}.text`,
          `must be at most ${MAX_PILL_TEXT_LENGTH} characters`,
        ),
      );
    } else if (CONTROL_CHAR_RE.test(trimmed)) {
      errors.push(
        issue('INVALID_CONTENT', `${path}.text`, 'must not contain control characters'),
      );
    } else {
      text = trimmed;
    }
  }
  let color = DEFAULT_OPTION_COLOR;
  if (value.color !== undefined) {
    if (typeof value.color !== 'string' || !TABLE_OPTION_COLORS.includes(value.color)) {
      errors.push(
        issue(
          'INVALID_OPTION_COLOR',
          `${path}.color`,
          `must be one of ${TABLE_OPTION_COLORS.join(', ')}`,
        ),
      );
    } else {
      color = value.color;
    }
  }
  return text === undefined ? null : { text, color };
}

function validateOptionsCell(errors, value, path) {
  if (isPlainObject(value)) {
    const pill = normalizePill(errors, value, path);
    return pill ? [pill] : [];
  }
  if (Array.isArray(value)) {
    if (value.length === 0) {
      errors.push(
        issue('INVALID_LENGTH', path, 'must contain at least one option pill'),
      );
      return [];
    }
    const pills = [];
    for (let index = 0; index < value.length; index += 1) {
      const pillPath = `${path}[${index}]`;
      if (!Object.prototype.hasOwnProperty.call(value, index)) {
        errors.push(
          issue('SPARSE_ARRAY', pillPath, 'sparse array holes are not allowed'),
        );
        continue;
      }
      const pill = normalizePill(errors, value[index], pillPath);
      if (pill) pills.push(pill);
    }
    return pills;
  }
  errors.push(
    issue('INVALID_TYPE', path, 'must be an option pill object or an array of pills'),
  );
  return [];
}

function validateCell(errors, value, dataType, path) {
  if (dataType === 'options') {
    return validateOptionsCell(errors, value, path);
  }
  if (dataType === 'number') {
    if (typeof value === 'number') {
      if (!Number.isFinite(value)) {
        errors.push(issue('INVALID_CONTENT', path, 'must be a finite number'));
        return null;
      }
      return value;
    }
    if (typeof value === 'string') {
      if (value.length > MAX_CELL_TEXT_LENGTH) {
        errors.push(
          issue(
            'INVALID_LENGTH',
            path,
            `must be at most ${MAX_CELL_TEXT_LENGTH} characters`,
          ),
        );
        return null;
      }
      if (CONTROL_CHAR_RE.test(value)) {
        errors.push(
          issue('INVALID_CONTENT', path, 'must not contain control characters'),
        );
        return null;
      }
      return value;
    }
    errors.push(issue('INVALID_TYPE', path, 'must be a finite number or a string'));
    return null;
  }
  // text / markdown
  if (typeof value === 'string') {
    if (value.length > MAX_CELL_TEXT_LENGTH) {
      errors.push(
        issue(
          'INVALID_LENGTH',
          path,
          `must be at most ${MAX_CELL_TEXT_LENGTH} characters`,
        ),
      );
      return null;
    }
    if (CONTROL_CHAR_RE.test(value)) {
      errors.push(
        issue('INVALID_CONTENT', path, 'must not contain control characters'),
      );
      return null;
    }
    return value;
  }
  if (typeof value === 'number' && Number.isFinite(value)) {
    return String(value);
  }
  errors.push(issue('INVALID_TYPE', path, 'must be a string'));
  return null;
}

/**
 * Validate and normalize a TableSpec without throwing.
 *
 * @param {unknown} input
 * @returns {{ok: boolean, errors: object[], table: object|null}}
 */
export function validateTableSpec(input) {
  const errors = [];
  if (!isPlainObject(input)) {
    return {
      ok: false,
      errors: [issue('INVALID_TYPE', '$', 'TableSpec must be a plain object')],
      table: null,
    };
  }

  for (const key of Object.keys(input)) {
    if (!TABLE_FIELDS.includes(key)) {
      errors.push(
        issue('UNKNOWN_FIELD', `$.${key}`, 'is not part of TableSpec'),
      );
    }
  }

  let title;
  if (input.title !== undefined) {
    if (typeof input.title !== 'string') {
      errors.push(issue('INVALID_TYPE', '$.title', 'must be a string'));
    } else {
      const trimmed = input.title.trim();
      if (trimmed === '') {
        errors.push(issue('INVALID_CONTENT', '$.title', 'must not be blank'));
      } else if (trimmed.length > MAX_TITLE_LENGTH) {
        errors.push(
          issue(
            'INVALID_LENGTH',
            '$.title',
            `must be at most ${MAX_TITLE_LENGTH} characters`,
          ),
        );
      } else if (CONTROL_CHAR_RE.test(trimmed)) {
        errors.push(
          issue('INVALID_CONTENT', '$.title', 'must not contain control characters'),
        );
      } else {
        title = trimmed;
      }
    }
  }

  let pageSize = DEFAULT_PAGE_SIZE;
  if (input.page_size !== undefined) {
    if (typeof input.page_size !== 'number' || !Number.isInteger(input.page_size)) {
      errors.push(issue('INVALID_TYPE', '$.page_size', 'must be an integer'));
    } else if (input.page_size < MIN_PAGE_SIZE || input.page_size > MAX_PAGE_SIZE) {
      errors.push(
        issue(
          'INVALID_LENGTH',
          '$.page_size',
          `must be between ${MIN_PAGE_SIZE} and ${MAX_PAGE_SIZE}`,
        ),
      );
    } else {
      pageSize = input.page_size;
    }
  }

  let rowHeight = DEFAULT_ROW_HEIGHT;
  if (input.row_height !== undefined) {
    if (typeof input.row_height !== 'string' || !TABLE_ROW_HEIGHTS.includes(input.row_height)) {
      errors.push(
        issue(
          'INVALID_ROW_HEIGHT',
          '$.row_height',
          `must be one of ${TABLE_ROW_HEIGHTS.join(', ')}`,
        ),
      );
    } else {
      rowHeight = input.row_height;
    }
  }

  let mode = DEFAULT_MODE;
  if (input.mode !== undefined) {
    if (typeof input.mode !== 'string' || !TABLE_MODES.includes(input.mode)) {
      errors.push(
        issue('INVALID_MODE', '$.mode', `must be one of ${TABLE_MODES.join(', ')}`),
      );
    } else {
      mode = input.mode;
    }
  }

  let wideImage;
  if (input.wide_image !== undefined) {
    const normalized = validateWideImage(errors, input.wide_image);
    if (normalized && typeof normalized.img_key === 'string') {
      wideImage = normalized;
    }
  }

  // Columns
  const normalizedColumns = [];
  const columnDefs = [];
  const seenNames = new Set();
  if (!Array.isArray(input.columns)) {
    errors.push(issue('INVALID_TYPE', '$.columns', 'must be an array'));
  } else if (input.columns.length === 0) {
    errors.push(
      issue('INVALID_LENGTH', '$.columns', 'must contain at least one column'),
    );
  } else {
    for (let index = 0; index < input.columns.length; index += 1) {
      const path = `$.columns[${index}]`;
      if (!Object.prototype.hasOwnProperty.call(input.columns, index)) {
        errors.push(
          issue('SPARSE_ARRAY', path, 'sparse array holes are not allowed'),
        );
        continue;
      }
      const column = input.columns[index];
      if (!isPlainObject(column)) {
        errors.push(issue('INVALID_TYPE', path, 'must be an object'));
        continue;
      }
      for (const key of Object.keys(column)) {
        if (!COLUMN_FIELDS.includes(key)) {
          errors.push(
            issue('UNKNOWN_FIELD', `${path}.${key}`, 'is not part of a table column'),
          );
        }
      }

      let name;
      if (!('name' in column)) {
        errors.push(issue('MISSING_FIELD', `${path}.name`, 'is required'));
      } else if (typeof column.name !== 'string') {
        errors.push(issue('INVALID_TYPE', `${path}.name`, 'must be a string'));
      } else if (column.name.trim() === '') {
        errors.push(issue('INVALID_CONTENT', `${path}.name`, 'must not be blank'));
      } else if (column.name.trim() !== column.name) {
        errors.push(
          issue('INVALID_CONTENT', `${path}.name`, 'must not have surrounding spaces'),
        );
      } else if (column.name.length > MAX_COLUMN_NAME_LENGTH) {
        errors.push(
          issue(
            'INVALID_LENGTH',
            `${path}.name`,
            `must be at most ${MAX_COLUMN_NAME_LENGTH} characters`,
          ),
        );
      } else if (CONTROL_CHAR_RE.test(column.name)) {
        errors.push(
          issue('INVALID_CONTENT', `${path}.name`, 'must not contain control characters'),
        );
      } else if (seenNames.has(column.name)) {
        errors.push(
          issue(
            'DUPLICATE_COLUMN_NAME',
            `${path}.name`,
            `duplicate column name "${column.name}"`,
          ),
        );
      } else {
        seenNames.add(column.name);
        name = column.name;
      }

      let displayName;
      if (!('display_name' in column)) {
        errors.push(issue('MISSING_FIELD', `${path}.display_name`, 'is required'));
      } else if (typeof column.display_name !== 'string') {
        errors.push(issue('INVALID_TYPE', `${path}.display_name`, 'must be a string'));
      } else {
        const trimmed = column.display_name.trim();
        if (trimmed === '') {
          errors.push(
            issue('INVALID_CONTENT', `${path}.display_name`, 'must not be blank'),
          );
        } else if (trimmed.length > MAX_DISPLAY_NAME_LENGTH) {
          errors.push(
            issue(
              'INVALID_LENGTH',
              `${path}.display_name`,
              `must be at most ${MAX_DISPLAY_NAME_LENGTH} characters`,
            ),
          );
        } else if (CONTROL_CHAR_RE.test(trimmed)) {
          errors.push(
            issue(
              'INVALID_CONTENT',
              `${path}.display_name`,
              'must not contain control characters',
            ),
          );
        } else {
          displayName = trimmed;
        }
      }

      let dataType = DEFAULT_DATA_TYPE;
      if (column.data_type !== undefined) {
        if (
          typeof column.data_type !== 'string' ||
          !TABLE_DATA_TYPES.includes(column.data_type)
        ) {
          errors.push(
            issue(
              'INVALID_DATA_TYPE',
              `${path}.data_type`,
              `must be one of ${TABLE_DATA_TYPES.join(', ')}`,
            ),
          );
        } else {
          dataType = column.data_type;
        }
      }

      let width;
      if (column.width !== undefined) {
        if (typeof column.width !== 'string') {
          errors.push(issue('INVALID_TYPE', `${path}.width`, 'must be a string'));
        } else {
          const trimmed = column.width.trim();
          if (trimmed === '') {
            errors.push(issue('INVALID_CONTENT', `${path}.width`, 'must not be blank'));
          } else if (trimmed.length > MAX_COLUMN_WIDTH_LENGTH) {
            errors.push(
              issue(
                'INVALID_LENGTH',
                `${path}.width`,
                `must be at most ${MAX_COLUMN_WIDTH_LENGTH} characters`,
              ),
            );
          } else if (CONTROL_CHAR_RE.test(trimmed)) {
            errors.push(
              issue(
                'INVALID_CONTENT',
                `${path}.width`,
                'must not contain control characters',
              ),
            );
          } else {
            width = trimmed;
          }
        }
      }

      let horizontalAlign;
      if (column.horizontal_align !== undefined) {
        if (
          typeof column.horizontal_align !== 'string' ||
          !TABLE_ALIGNMENTS.includes(column.horizontal_align)
        ) {
          errors.push(
            issue(
              'INVALID_ALIGNMENT',
              `${path}.horizontal_align`,
              `must be one of ${TABLE_ALIGNMENTS.join(', ')}`,
            ),
          );
        } else {
          horizontalAlign = column.horizontal_align;
        }
      }

      if (name !== undefined) {
        columnDefs.push({ name, data_type: dataType });
      }
      if (name !== undefined && displayName !== undefined) {
        const normalized = {
          name,
          display_name: displayName,
          data_type: dataType,
        };
        if (width !== undefined) normalized.width = width;
        if (horizontalAlign !== undefined) {
          normalized.horizontal_align = horizontalAlign;
        }
        normalizedColumns.push(normalized);
      }
    }
  }

  // Rows
  const normalizedRows = [];
  const knownNames = new Set(columnDefs.map((column) => column.name));
  if (!Array.isArray(input.rows)) {
    errors.push(issue('INVALID_TYPE', '$.rows', 'must be an array'));
  } else {
    for (let rowIndex = 0; rowIndex < input.rows.length; rowIndex += 1) {
      const rowPath = `$.rows[${rowIndex}]`;
      if (!Object.prototype.hasOwnProperty.call(input.rows, rowIndex)) {
        errors.push(
          issue('SPARSE_ARRAY', rowPath, 'sparse array holes are not allowed'),
        );
        continue;
      }
      const row = input.rows[rowIndex];
      if (!isPlainObject(row)) {
        errors.push(issue('INVALID_TYPE', rowPath, 'must be an object'));
        continue;
      }
      for (const key of Object.keys(row)) {
        if (!knownNames.has(key)) {
          errors.push(
            issue(
              'UNKNOWN_FIELD',
              `${rowPath}.${key}`,
              `is not a column name in TableSpec.columns`,
            ),
          );
        }
      }
      const normalizedRow = {};
      for (const column of columnDefs) {
        const cellPath = `${rowPath}.${column.name}`;
        if (!(column.name in row)) {
          errors.push(issue('MISSING_FIELD', cellPath, 'is required'));
          continue;
        }
        const normalizedCell = validateCell(
          errors,
          row[column.name],
          column.data_type,
          cellPath,
        );
        if (normalizedCell !== null) {
          normalizedRow[column.name] = normalizedCell;
        }
      }
      normalizedRows.push(normalizedRow);
    }
  }

  if (errors.length > 0) {
    errors.sort(
      (left, right) =>
        left.path.localeCompare(right.path) || left.code.localeCompare(right.code),
    );
    return { ok: false, errors, table: null };
  }

  const table = {
    columns: normalizedColumns,
    rows: normalizedRows,
    page_size: pageSize,
    row_height: rowHeight,
    mode,
  };
  if (title !== undefined) table.title = title;
  if (wideImage !== undefined) table.wide_image = wideImage;
  return { ok: true, errors: [], table };
}

/**
 * @param {unknown} input
 * @returns {object} normalized TableSpec
 * @throws {TableSpecError}
 */
export function assertValidTableSpec(input) {
  const result = validateTableSpec(input);
  if (!result.ok) throw new TableSpecError(result.errors);
  return result.table;
}

/**
 * @param {unknown} input
 * @returns {object} normalized TableSpec
 */
export function normalizeTableSpec(input) {
  return assertValidTableSpec(input);
}

function cellToPlainText(column, value) {
  if (column.data_type === 'options') {
    const pills = Array.isArray(value) ? value : [value];
    return pills.map((pill) => String(pill?.text ?? '')).join(' / ');
  }
  return String(value ?? '');
}

function resolveNormalizedMode(spec) {
  if (spec.mode !== 'auto') return spec.mode;
  if (spec.columns.length > NATIVE_TABLE_MAX_COLUMNS) return 'wide_fallback';
  for (const row of spec.rows) {
    for (const column of spec.columns) {
      const text = cellToPlainText(column, row[column.name]);
      if (
        text.includes('\n') ||
        measureVisualWidth(text) > NATIVE_TABLE_MAX_CELL_VISUAL_WIDTH
      ) {
        return 'kv_cards';
      }
    }
  }
  return 'native_table';
}

/**
 * Resolve the adaptive layout mode for a TableSpec.
 *
 * @param {object} tableSpec TableSpec (raw or normalized)
 * @returns {'native_table' | 'kv_cards' | 'wide_fallback'}
 */
export function resolveTableLayoutMode(tableSpec) {
  const spec = normalizeTableSpec(tableSpec);
  return resolveNormalizedMode(spec);
}

function titleElement(spec) {
  return spec.title
    ? { tag: 'markdown', content: `**${spec.title}**` }
    : null;
}

function buildKvRowElement(spec, row, index) {
  const [first, ...rest] = spec.columns;
  const lines = [`**${index + 1}. ${cellToPlainText(first, row[first.name])}**`];
  for (const column of rest) {
    lines.push(
      `- **${column.display_name}**：${cellToPlainText(column, row[column.name])}`,
    );
  }
  return { tag: 'markdown', content: lines.join('\n') };
}

function buildKvRowElements(spec) {
  const elements = [];
  spec.rows.forEach((row, index) => {
    if (index > 0) elements.push({ tag: 'hr' });
    elements.push(buildKvRowElement(spec, row, index));
  });
  return elements;
}

function buildNativeTableElement(spec) {
  const columns = spec.columns.map((column) => {
    const entry = {
      name: column.name,
      display_name: column.display_name,
      data_type: column.data_type,
    };
    if (column.width !== undefined) entry.width = column.width;
    if (column.horizontal_align !== undefined) {
      entry.horizontal_align = column.horizontal_align;
    }
    return entry;
  });
  const rows = spec.rows.map((row) => {
    const output = {};
    for (const column of spec.columns) {
      const cell = row[column.name];
      output[column.name] =
        column.data_type === 'options'
          ? cell.map((pill) => ({ text: pill.text, color: pill.color }))
          : cell;
    }
    return output;
  });
  return {
    tag: 'table',
    page_size: spec.page_size,
    row_height: spec.row_height,
    header_style: {
      text_align: 'left',
      text_size: 'normal',
      background_style: 'grey',
      bold: true,
      lines: 1,
    },
    columns,
    rows,
  };
}

/**
 * Render a TableSpec into Card 2.0 body elements using the resolved layout.
 *
 * @param {object} tableSpec TableSpec (raw or normalized)
 * @returns {object[]} Card 2.0 elements
 */
export function renderTableElements(tableSpec) {
  const spec = normalizeTableSpec(tableSpec);
  const mode = resolveNormalizedMode(spec);
  const elements = [];
  const title = titleElement(spec);
  if (title) elements.push(title);

  if (mode === 'native_table') {
    elements.push(buildNativeTableElement(spec));
    return elements;
  }

  if (mode === 'kv_cards') {
    elements.push(...buildKvRowElements(spec));
    return elements;
  }

  // wide_fallback
  if (spec.wide_image?.img_key) {
    elements.push(
      buildImageElement({
        img_key: spec.wide_image.img_key,
        alt: spec.wide_image.alt,
      }),
    );
    elements.push({
      tag: 'markdown',
      content: `共 ${spec.columns.length} 列 × ${spec.rows.length} 行，点击图片可全屏缩放查看`,
    });
    return elements;
  }

  elements.push({
    tag: 'markdown',
    content: `⚠️ 表格共 ${spec.columns.length} 列（超过飞书原生表格建议列数 ${NATIVE_TABLE_MAX_COLUMNS}），已自动转为移动友好分条摘要`,
  });
  elements.push(...buildKvRowElements(spec));
  return elements;
}

/**
 * Render a complete standalone Card 2.0 for one TableSpec.
 *
 * @param {object} tableSpec TableSpec (raw or normalized)
 * @param {{title?: string, subtitle?: string, header_template?: string}} [options]
 * @returns {object} Card 2.0 JSON
 */
export function renderTableCard(
  tableSpec,
  { title, subtitle, header_template: headerTemplate } = {},
) {
  const spec = normalizeTableSpec(tableSpec);

  let headerTitle = spec.title ?? '数据表格';
  if (title !== undefined) {
    if (typeof title !== 'string') {
      throw new RangeError('renderTableCard title must be a string.');
    }
    if (CONTROL_CHAR_RE.test(title)) {
      throw new RangeError(
        'renderTableCard title must not contain control characters.',
      );
    }
    const trimmed = title.trim();
    if (trimmed.length > MAX_TITLE_LENGTH) {
      throw new RangeError(
        `renderTableCard title must be at most ${MAX_TITLE_LENGTH} characters.`,
      );
    }
    if (trimmed !== '') headerTitle = trimmed;
  }

  let template = 'blue';
  if (headerTemplate !== undefined) {
    if (
      typeof headerTemplate !== 'string' ||
      !HEADER_TEMPLATES.includes(headerTemplate)
    ) {
      throw new RangeError(
        `renderTableCard header_template must be one of ${HEADER_TEMPLATES.join(', ')}.`,
      );
    }
    template = headerTemplate;
  }

  const elements = [];
  if (subtitle !== undefined) {
    if (typeof subtitle !== 'string') {
      throw new RangeError('renderTableCard subtitle must be a string.');
    }
    if (CONTROL_CHAR_RE.test(subtitle)) {
      throw new RangeError(
        'renderTableCard subtitle must not contain control characters.',
      );
    }
    const trimmed = subtitle.trim();
    if (trimmed !== '') elements.push({ tag: 'markdown', content: trimmed });
  }
  elements.push(...renderTableElements(spec));

  return {
    schema: '2.0',
    config: { wide_screen_mode: true, update_multi: true },
    header: {
      title: { tag: 'plain_text', content: headerTitle },
      template,
    },
    body: { elements },
  };
}
