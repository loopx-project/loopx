import type { AssessmentCitation } from '../../../../../../loopx/control_plane/capabilities/trajectory_assessment_types';
import type { TrajectoryCaseStudy } from '../../../../../../loopx/control_plane/capabilities/trajectory_case_study';
import { ActionError } from './actions';
import { getLoopxHostId, loopxApiPath } from './host-url';

export interface CaseStudyScope {
  goal_id: string;
  case_id: string;
  run_id: string;
  revision: string;
  window: string;
}

export interface CaseStudyPackSummary {
  pack_id: string;
  owner_goal_id?: string;
  analysis_key: string;
  title: string;
  scope: CaseStudyScope;
  availability: 'available' | 'unavailable';
  reason_code: string | null;
  case_study_summary?: {
    title: string;
    language: 'zh' | 'en';
  };
}

export interface CaseStudyPackDetail extends CaseStudyPackSummary {
  objective: string;
  applicability: 'current' | 'historical';
  case_study?: TrajectoryCaseStudy;
}

export interface CaseStudyCatalogRead {
  catalog: {
    default_pack_id: string | null;
    packs: CaseStudyPackSummary[];
    unreadable_pack_ids?: string[];
  };
  pack: CaseStudyPackDetail | null;
}

export interface CaseStudyCitationRead {
  source_id: string;
  artifact: string;
  first_line: number;
  last_line: number;
  text: string;
  applicability: 'current' | 'historical';
}

export type CaseStudySeries = NonNullable<TrajectoryCaseStudy['sections'][number]['series']>;

export interface CaseSeriesPointLayout {
  label: string;
  value: number | null;
  formattedValue: string | null;
  barStartPct: number | null;
  barWidthPct: number | null;
  markPct: number | null;
}

export interface CaseSeriesLayout {
  zeroPct: number;
  points: CaseSeriesPointLayout[];
}

/**
 * Pure zero-baseline layout for categorical case-study series.
 * Missing observations (`value: null`) stay explicitly unrecorded and are never interpolated.
 */
export function computeCaseSeriesLayout(series: CaseStudySeries, locale = 'zh-CN'): CaseSeriesLayout {
  const numericValues = series.points.flatMap(point =>
    point.value !== null && Number.isFinite(point.value) ? [point.value] : [],
  );
  const magnitude = Math.max(0, ...numericValues.map(Math.abs)) || 1;
  const scaled = numericValues.map(value => value / magnitude);
  const low = Math.min(0, ...scaled);
  const span = Math.max(0, ...scaled) - low || 1;
  const toPercent = (value: number) => ((value / magnitude - low) * 100) / span;
  const zeroPct = toPercent(0);
  const decimal = new Intl.NumberFormat(locale, { maximumSignificantDigits: 12 });
  const scientific = new Intl.NumberFormat(locale, { notation: 'scientific', maximumSignificantDigits: 8 });
  const format = (value: number): string => {
    const abs = Math.abs(value);
    return (abs !== 0 && (abs < 1e-6 || abs >= 1e12) ? scientific : decimal).format(value);
  };

  return {
    zeroPct,
    points: series.points.map(point => {
      if (point.value === null || !Number.isFinite(point.value)) {
        return {
          label: point.label,
          value: null,
          formattedValue: null,
          barStartPct: null,
          barWidthPct: null,
          markPct: null,
        };
      }
      const endPct = toPercent(point.value);
      return {
        label: point.label,
        value: point.value,
        formattedValue: format(point.value),
        barStartPct: Math.min(endPct, zeroPct),
        barWidthPct: Math.abs(endPct - zeroPct),
        markPct: endPct,
      };
    }),
  };
}

function packOwnerGoalId(pack: { owner_goal_id?: string; scope?: { goal_id?: string } }): string | undefined {
  return pack.owner_goal_id ?? pack.scope?.goal_id;
}

async function fetchResearchAnalysisJson(
  token: string | undefined,
  goalId: string,
  subpath: '' | '/citation',
  params: Record<string, string>,
  signal: AbortSignal,
  hostId: string | null,
): Promise<Record<string, unknown>> {
  if (getLoopxHostId() !== hostId) {
    throw new Error('Selected machine changed. Reopen the detail.');
  }
  const query = new URLSearchParams({ goal_id: goalId, ...params });
  const response = await fetch(
    loopxApiPath(`/api/loopx/api/chat/research-analysis${subpath}?${query}`, hostId),
    {
      signal,
      headers: token ? { Authorization: `Bearer ${token}` } : undefined,
    },
  );
  const body = (await response.json()) as Record<string, unknown>;
  if (signal.aborted || getLoopxHostId() !== hostId) {
    throw new Error('Selected machine changed. Reopen the detail.');
  }
  if (!response.ok || body.ok === false) {
    throw new ActionError(
      response.status,
      typeof body.error_code === 'string' ? body.error_code : 'research_unavailable',
      typeof body.error === 'string' ? body.error : 'Research analysis unavailable',
    );
  }
  return body;
}

function validateCatalogEnvelope(body: Record<string, unknown>, goalId: string, expectedPackId: string | null): CaseStudyCatalogRead {
  const catalog = body.catalog as CaseStudyCatalogRead['catalog'] | undefined;
  const pack = (body.pack ?? null) as CaseStudyPackDetail | null;
  if (!catalog || !Array.isArray(catalog.packs)) {
    throw new Error('Invalid research case study catalog');
  }
  if (catalog.packs.some(item => packOwnerGoalId(item) !== goalId)) {
    throw new Error('Case study scope mismatch');
  }
  if (pack && (packOwnerGoalId(pack) !== goalId || (expectedPackId && pack.pack_id !== expectedPackId))) {
    throw new Error('Case study scope mismatch');
  }
  return { catalog, pack };
}

/**
 * Read-only discovery of authored `TrajectoryCaseStudy` companions on a Goal.
 * Never triggers model execution (`GET` only); if the default pack has no case study
 * while another registered pack in the same Goal does, loads that first case-study pack.
 */
export async function readCaseStudyCatalog(
  token: string | undefined,
  goalId: string,
  packId: string | null,
  signal: AbortSignal,
  hostId: string | null = getLoopxHostId(),
): Promise<CaseStudyCatalogRead> {
  const initialBody = await fetchResearchAnalysisJson(
    token,
    goalId,
    '',
    packId ? { pack_id: packId } : {},
    signal,
    hostId,
  );
  const initial = validateCatalogEnvelope(initialBody, goalId, packId);
  if (packId === null && !initial.pack?.case_study) {
    const firstWithStudy = initial.catalog.packs.find(item => Boolean(item.case_study_summary));
    if (firstWithStudy && firstWithStudy.pack_id !== initial.pack?.pack_id) {
      const followBody = await fetchResearchAnalysisJson(
        token,
        goalId,
        '',
        { pack_id: firstWithStudy.pack_id },
        signal,
        hostId,
      );
      return validateCatalogEnvelope(followBody, goalId, firstWithStudy.pack_id);
    }
  }
  return initial;
}

/**
 * Read exact cited source lines for a registered case study without interpreting nested shell/HTML payloads.
 */
export async function readCaseStudyCitation(
  token: string | undefined,
  goalId: string,
  pack: Pick<CaseStudyPackDetail, 'pack_id' | 'analysis_key'>,
  citation: AssessmentCitation,
  signal: AbortSignal,
  hostId: string | null = getLoopxHostId(),
): Promise<CaseStudyCitationRead> {
  const body = await fetchResearchAnalysisJson(
    token,
    goalId,
    '/citation',
    {
      pack_id: pack.pack_id,
      analysis_key: pack.analysis_key,
      source_id: citation.source_id,
      first_line: String(citation.first_line),
      last_line: String(citation.last_line),
    },
    signal,
    hostId,
  );
  if (
    body.source_id !== citation.source_id ||
    body.first_line !== citation.first_line ||
    body.last_line !== citation.last_line ||
    typeof body.artifact !== 'string' ||
    typeof body.text !== 'string' ||
    (body.applicability !== 'current' && body.applicability !== 'historical')
  ) {
    throw new Error('Citation evidence mismatch');
  }
  return {
    source_id: body.source_id,
    artifact: body.artifact,
    first_line: body.first_line,
    last_line: body.last_line,
    text: body.text,
    applicability: body.applicability,
  };
}
