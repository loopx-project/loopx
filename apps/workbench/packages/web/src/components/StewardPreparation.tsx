import { useEffect, useRef, useState } from 'react';
import { t } from '../i18n';
import { getLoopxHostId } from '../loopx/host-url';
import { type LarkBridgeConnection } from '../loopx/lark-bridge';
import { preparedIdentityMatches, stewardPreparationClient, type StewardPreparationPlan } from '../loopx/steward-preparation';
import { DialogSurface } from './Dialog';

/** One existing binding, one immutable machine route, one explicit confirmation. */
export function StewardPreparation({ token, hostId, connection, onClose }: {
  token: string | undefined; hostId: string | null; connection: LarkBridgeConnection; onClose: (connection?: LarkBridgeConnection) => void;
}) {
  const [client] = useState(() => stewardPreparationClient(token, hostId, connection.bindingId));
  const [plan, setPlan] = useState<StewardPreparationPlan | null>(null);
  const [actor, setActor] = useState<LarkBridgeConnection | null>(null);
  const [busy, setBusy] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [verified, setVerified] = useState(false);
  const alive = useRef(false), pending = useRef(false);
  const attempted = useRef<StewardPreparationPlan | null>(null);
  const active = () => alive.current && getLoopxHostId() === hostId;

  const read = async (expected?: StewardPreparationPlan) => {
    if (active()) setVerified(false);
    const next = await client.read();
    if (!active()) return;
    setActor(next.connection);
    setVerified(expected ? preparedIdentityMatches(next.connection, expected)
      : next.connection.managedSteward?.available === true && next.connection.managedSteward.prepared
        && !!next.connection.managedSteward.goalId && !!next.connection.managedSteward.agentId && !!next.connection.managedSteward.sessionId);
    if (expected && !preparedIdentityMatches(next.connection, expected)) throw new Error(t('loopx.prepare.unverified'));
    return next;
  };
  const preview = async () => {
    if (pending.current) return;
    pending.current = true;
    setBusy(true); setError(null); setPlan(null);
    try {
      const next = await read(attempted.current ?? undefined);
      if (attempted.current) return;
      if (!next || next.connection.managedSteward?.prepared) return;
      if (!next.connection.managedSteward?.available) throw new Error(t('loopx.prepare.unavailable'));
      const nextPlan = await client.preview();
      if (nextPlan.already_prepared) await read(nextPlan);
      else if (active()) setPlan(nextPlan);
    } catch (err) {
      if (active()) setError(err instanceof Error ? err.message : String(err));
    } finally {
      pending.current = false;
      if (active()) setBusy(false);
    }
  };
  useEffect(() => {
    alive.current = true;
    void preview();
    return () => { alive.current = false; };
    // The parent keys this instance by machine, credentials and connection revision.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const apply = async () => {
    if (!active() || pending.current || !plan) return;
    pending.current = true;
    setBusy(true); setError(null); setPlan(null);
    attempted.current = plan;
    let failure: string | null = null;
    try { await client.apply(plan); }
    catch (err) { failure = err instanceof Error ? err.message : String(err); }
    // An interrupted request does not cancel a committed write. Always inspect the original actor.
    try {
      // Only a current, matching authoritative readback supersedes the POST error.
      if (await read(plan)) failure = null;
    }
    catch (err) { failure = [failure, err instanceof Error ? err.message : String(err)].filter(Boolean).join(' '); }
    if (active()) { setError(failure); setBusy(false); }
    pending.current = false;
  };
  const identity = plan ?? attempted.current ?? (actor?.managedSteward?.prepared ? {
    session_id: actor.managedSteward.sessionId, goal_id: actor.managedSteward.goalId, agent_id: actor.managedSteward.agentId,
  } : null);
  const close = () => onClose(actor ?? undefined);
  return <DialogSurface labelledBy="steward-prepare-title" onClose={close} className="steward-preparation">
    <h2 id="steward-prepare-title" className="dialog-title">{t('loopx.prepare.title')}</h2>
    <p>{connection.projectTitle} · {connection.appRef}</p>
    <p className="dialog-message">{t('loopx.prepare.effect')}</p>
    {busy && <p role="status">{attempted.current ? t('loopx.prepare.checking') : t('common.loading')}</p>}
    {error && <p role="alert" className="personal-warning">{error}</p>}
    {verified && <p role="status">{t('loopx.prepare.verified')}</p>}
    {!busy && !verified && !plan && <p role="status">{t('loopx.prepare.unverified')}</p>}
    {identity && <dl className="loopx-bridge-diag-grid">
      <dt>{t('loopx.prepare.session')}</dt><dd><code>{identity.session_id}</code></dd>
      <dt>Goal</dt><dd><code>{identity.goal_id}</code></dd>
      <dt>Agent</dt><dd><code>{identity.agent_id}</code></dd>
    </dl>}
    <div className="dialog-actions">
      <button className="ghost" type="button" onClick={close}>{t('common.close')}</button>
      {plan && !busy && <button className="primary" type="button" onClick={() => void apply()}>{t('loopx.prepare.confirm')}</button>}
      {!plan && !busy && !verified && <button className="ghost" type="button" onClick={() => void preview()}>{t('loopx.prepare.recheck')}</button>}
    </div>
  </DialogSurface>;
}
