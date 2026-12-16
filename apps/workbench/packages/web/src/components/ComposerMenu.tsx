import type { AgentInfo, SlashCommand } from '../api';
import { IconAgents, IconBolt, IconCheck, IconChevron, IconImage, IconList, IconPen, IconQuote, IconSparkle, IconTarget } from './icons';
import { t } from '../i18n';

export type GoalCapability = NonNullable<AgentInfo['capabilities']['goal']>;
export type GoalAction = NonNullable<GoalCapability['actions']>[number];

/** Live agents keep controls on their card; other agents need the menu as their control surface. */
export function goalMenuActions(goal: GoalCapability, running: boolean, plan: boolean) {
  return (goal.actions ?? []).filter(action => !goal.live || action === 'set').map(action => ({
    action,
    blocked: running && !goal.controls.some(control => control === action) ? t('composerMenu.afterTurn')
      : plan && (action === 'set' || action === 'resume') ? t('composerMenu.planFirst') : '',
  }));
}

interface Props {
  commands: SlashCommand[];
  dispatchMode?: DispatchMode;
  planMode?: { active: boolean; disabled: boolean; onChange: (active: boolean) => void };
  writingMode?: WritingMode;
  goal?: GoalCapability;
  running: boolean;
  attachTitle: string;
  attachDisabled?: boolean;
  onAttach: () => void;
  onReference?: () => void;
  onStewardDispatch?: () => void;
  stewardDispatchDisabled?: boolean;
  onBrowse: (section: 'actions' | 'skills') => void;
  onGoal: (action: GoalAction) => void;
  collaboration?: { active: boolean; open: () => void };
  close: () => void;
}

/** Writing mode belongs to the hub, so every agent has it. */
export interface WritingMode { active: boolean; disabled: boolean; onChange: (active: boolean) => void }
/** One explicit task send in a Goal member conversation; ordinary sends stay chat messages. */
export interface DispatchMode { active: boolean; disabled: boolean; hint?: string; onChange: (active: boolean) => void }

export function ComposerMenu({
  commands,
  dispatchMode,
  planMode,
  writingMode,
  goal,
  running,
  attachTitle,
  attachDisabled,
  onAttach,
  onReference,
  onStewardDispatch,
  stewardDispatchDisabled,
  onBrowse,
  onGoal,
  collaboration,
  close,
}: Props) {
  const unknownKinds = commands.some(c => !c.kind);
  const skillTitle = unknownKinds ? t('composerMenu.skillsAndCommands') : t('composerMenu.skills');
  const pick = (action: () => void) => { close(); action(); };

  return <div className="composer-menu-list" data-testid="composer-plus-menu">
    <button
      type="button"
      role="menuitem"
      className="pop-item"
      data-testid="composer-menu-attach"
      title={attachTitle}
      disabled={attachDisabled}
      onClick={() => pick(onAttach)}
    >
      <span className="pop-item-icon"><IconImage size={18} /></span>
      <span className="pop-item-text">
        <span className="pop-item-label">{t('composerMenu.uploadFiles')}</span>
      </span>
    </button>
    {(onReference || collaboration) && <div className="pop-divider" />}
    {onReference && <button type="button" role="menuitem" className="pop-item" onClick={() => pick(onReference)}><span className="pop-item-icon"><IconQuote size={18} /></span><span className="pop-item-label">{t('references.add')}</span></button>}
    {collaboration && <button type="button" role="menuitem" className="pop-item" title={collaboration.active ? t('app.collabOn') : t('app.collab')} onClick={() => pick(collaboration.open)}>
      <span className="pop-item-icon"><IconAgents size={18} /></span><span className="pop-item-label">{t('app.collab')}</span>
      {collaboration.active && <span className="pop-item-check"><IconCheck size={16} /></span>}
    </button>}
    {(dispatchMode || onStewardDispatch || planMode || writingMode || goal) && <div className="pop-divider" />}
    {dispatchMode && <button type="button" role="menuitemcheckbox" aria-checked={dispatchMode.active} className="pop-item"
      data-testid="composer-menu-dispatch" disabled={dispatchMode.disabled}
      title={dispatchMode.disabled ? dispatchMode.hint : t('composerMenu.dispatchHint')}
      onClick={() => pick(() => dispatchMode.onChange(!dispatchMode.active))}>
      <span className="pop-item-icon"><IconTarget size={18} /></span>
      <span className="pop-item-text"><span className="pop-item-label">{t('composerMenu.dispatch')}</span>
        {dispatchMode.disabled && dispatchMode.hint && <small className="pop-item-hint">{dispatchMode.hint}</small>}</span>
      {dispatchMode.active && <span className="pop-item-check"><IconCheck size={16} /></span>}
    </button>}
    {onStewardDispatch && <button type="button" role="menuitem" className="pop-item" data-testid="composer-menu-steward-dispatch"
      disabled={stewardDispatchDisabled} title={stewardDispatchDisabled ? t('composerMenu.stewardDispatchFiles') : t('composerMenu.stewardDispatchHint')}
      onClick={() => pick(onStewardDispatch)}>
      <span className="pop-item-icon"><IconSparkle size={18} /></span>
      <span className="pop-item-text"><span className="pop-item-label">{t('composerMenu.stewardDispatch')}</span></span>
    </button>}
    {planMode && <button type="button" role="menuitemcheckbox" aria-checked={planMode.active} className="pop-item" disabled={planMode.disabled}
      title={planMode.disabled ? t('composerMenu.planAfterTurn') : planMode.active ? t('composerMenu.planOff') : t('composerMenu.planOn')}
      onClick={() => pick(() => planMode.onChange(!planMode.active))}>
      <span className="pop-item-icon"><IconList size={18} /></span>
      <span className="pop-item-text"><span className="pop-item-label">{t('composerMenu.planMode')}</span></span>
      {planMode.active && <span className="pop-item-check"><IconCheck size={16} /></span>}
    </button>}
    {writingMode && <button type="button" role="menuitemcheckbox" aria-checked={writingMode.active} className="pop-item" disabled={writingMode.disabled}
      title={writingMode.active ? t('writing.off') : t('writing.on')}
      onClick={() => pick(() => writingMode.onChange(!writingMode.active))}>
      <span className="pop-item-icon"><IconPen size={18} /></span>
      <span className="pop-item-text"><span className="pop-item-label">{t('writing.mode')}</span><small className="pop-item-hint">{t('writing.modeHint')}</small></span>
      {writingMode.active && <span className="pop-item-check"><IconCheck size={16} /></span>}
    </button>}
    {goal && goalMenuActions(goal, running, !!planMode?.active).map(({ action, blocked }) => (
      <button key={action} type="button" role="menuitem" className="pop-item" disabled={!!blocked}
        title={blocked || (action === 'set' ? t('composer.goalSetHint') : undefined)}
        onClick={() => pick(() => onGoal(action))}>
        <span className="pop-item-icon"><IconTarget size={18} /></span>
        <span className="pop-item-text"><span className="pop-item-label">{t(`goal.${action}`)}</span>{blocked && <small className="pop-item-hint">{blocked}</small>}</span>
      </button>
    ))}
    <div className="pop-divider" />
    <button type="button" role="menuitem" className="pop-item" onClick={() => pick(() => onBrowse('actions'))}>
      <span className="pop-item-icon"><IconBolt size={18} /></span><span className="pop-item-text"><span className="pop-item-label">{t('composerMenu.actions')}</span></span><IconChevron size={14} />
    </button>
    <button type="button" role="menuitem" className="pop-item" onClick={() => pick(() => onBrowse('skills'))}>
      <span className="pop-item-icon"><IconSparkle size={18} /></span><span className="pop-item-text"><span className="pop-item-label">{skillTitle}</span></span><IconChevron size={14} />
    </button>
  </div>;
}
