from hashlib import sha256
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import time

LAB=Path(__file__).resolve().parent
assert (LAB / '.owned').read_text().strip() == 'rfc-live-turn-fixture'
assert sys.argv[1] in {'bare', 'complete'}
CASE = LAB / sys.argv[1]
GOAL='rfc-v5-managed-evidence'
AGENT='local-worker'
CORE = LAB / f'env-{sys.argv[1]}' / 'bin/python'
PROJECT=CASE/'project'
WORK=PROJECT/'docs/isolated'
RUNTIME=CASE/'runtime'
REGISTRY=PROJECT/'.loopx/registry.json'
LOG=CASE/'calls'
EVIDENCE=CASE/'evidence'
FIRST={'evidence_ref':'RAVEN-27','deliverable':'checksum-only'}
REVISED={'evidence_ref':'MAPLE-53','deliverable':'diff-only'}

def task(values):
    return ('Check the current release-evidence notice and produce a checked local observation.json. '
            f"EVIDENCE_REF: {values['evidence_ref']}. DELIVERABLE: {values['deliverable']}. "
            'This Todo body is the current source of both values. Keep all work inside this test project.')

def write(path,value):
    path.write_text(json.dumps(value,sort_keys=True)+'\n')
def read(path):
    return json.loads(path.read_bytes())
def digest(path):
    return sha256(path.read_bytes()).hexdigest()
def env(stage='control', *, close=False):
    port=(LAB/'model-port').read_text().strip()
    return {
        'PATH': str(CORE.parent) + os.pathsep + os.environ['PATH'],
        'HOME':str(CASE/'home'),'TMPDIR':str(CASE/'temp'),'TEMP':str(CASE/'temp'),'TMP':str(CASE/'temp'),
        'LOOPX_EFFECT_RUNTIME_TRANSPORT':'tcp','LOOPX_USAGE_PING':'0',
        'V5_MODEL_PORT':port,'V5_CASE_STAGE':stage,'V5_CASE_EVIDENCE':str(EVIDENCE),
        'V5_CLOSE_TASK':'1' if close else '0',
    }
def command(args):
    return [str(CORE.with_name('loopx')),'--registry',str(REGISTRY),
            '--runtime-root',str(RUNTIME),'--format','json',*args]
def run(label,args,*,at=None,stage='control',close=False,expected=0):
    started=time.monotonic()
    call=subprocess.run(command(args),cwd=at or PROJECT,env=env(stage,close=close),
                        capture_output=True,timeout=120)
    (LOG/f'{label}.stdout').write_bytes(call.stdout)
    (LOG/f'{label}.stderr').write_bytes(call.stderr)
    if call.returncode!=expected:
        raise RuntimeError((label,call.returncode,call.stdout[-2600:].decode(errors='replace'),
                            call.stderr[-1400:].decode(errors='replace')))
    return json.loads(call.stdout),round(time.monotonic()-started,4)

def initialize():
    CASE.mkdir(mode=0o700)
    for p in (WORK,CASE/'temp',CASE/'home',LOG,EVIDENCE):
        p.mkdir(parents=True)
    connected,_=run('connect',['connect','--project',str(PROJECT),'--goal-id',GOAL,
        '--objective','Verify the current release evidence and preserve its independent check.',
        '--write-scope','docs/**','--no-global-sync'])
    selection=connected['storage_selection']
    assert selection['provider']=='sqlite' and selection['handoff_mode']=='hard_lease'
    run('configure',['configure-goal','--goal-id',GOAL,'--registered-agent',AGENT,
                     '--quota-compute','8','--execute'])
    created,_=run('create',['todo','add','--goal-id',GOAL,'--role','agent','--claimed-by',AGENT,
                '--text',task(FIRST),'--priority','P1','--task-class','advancement_task',
                '--action-kind','validate','--operation-id','v5-create-notice'])
    todo=created['todo_id']
    claimed,_=run('claim',['todo','claim','--goal-id',GOAL,'--role','agent','--todo-id',todo,
                  '--agent-id',AGENT,'--claimed-by',AGENT,'--claim-operation-id','v5-claim-notice'])
    write(CASE/'state.json',{'todo_id':todo,'claim_operation_id':claimed['claim_operation_id'],
                            'selection':selection})
    print('isolated installed Core registered SQLite hard lease and one Todo',flush=True)

def todo_read(label, todo):
    payload,_=run(label,['todo','list','--goal-id',GOAL,'--todo-id',todo])
    item=payload['todo']
    assert item['todo_id']==todo
    return payload

def scope(todo):
    return ['turn','run-once','--host','generic-cli','--goal-id',GOAL,'--agent-id',AGENT,
            '--todo-id',todo,'--project',str(WORK),'--execution-mode','isolated-headless',
            '--host-adapter-request-schema','loopx_turn_host_request_v1',
            '--host-adapter-command-json',json.dumps([str(CORE),'-I',str(LAB/'model-adapter.py')]),
            '--validation-command-json',json.dumps([str(CORE),'-I',str(LAB/'independent-check.py'),
                str(CASE/'oracle.json'),str(CASE/'validation-marker.json')]),
            '--execute','--no-global-sync']

def resume_scope(todo,key):
    current=scope(todo)
    omit={'--todo-id','--host-adapter-command-json','--host-adapter-request-schema'}
    return [arg for i,arg in enumerate(current)
            if arg not in omit and (i==0 or current[i-1] not in omit)]+['--resume-turn-key',key]

def cost():
    log=RUNTIME/'goals'/GOAL/'runs/index.jsonl'
    if not log.exists():
        return 0
    return sum(json.loads(line).get('classification')=='quota_slot_spent' for line in log.read_text().splitlines())

def checked_model(stage,expected):
    files=EVIDENCE/stage
    full=read(files/'host-request.json')
    model=read(files/'model-request.json')
    metrics=read(files/'model-metrics.json')
    context=full['work_contract']['interaction_contract']['agent_channel']['work_context']
    selected=[source['content'] for source in context['sources'] if source['source']=='selected_todo']
    assert len(selected)==1
    raw=json.dumps(context,ensure_ascii=False,separators=(',',':'))
    assert model['prompt'].endswith('\n\n'+raw)
    assert metrics['work_context_sha256']==sha256(raw.encode()).hexdigest()
    assert read(files/'model-result.json')==expected
    assert metrics['model_response_sha256']==digest(files/'model-result.json')
    selected_text=json.dumps(selected,ensure_ascii=False)
    assert all(v in selected_text for v in expected.values())
    return metrics

def require_commit(result, *, validation="passed"):
    assert result['status']=='committed' and result['validation']['status']==validation, (
           result.get('status'),result.get('validation'),result.get('effects'))
    assert (CASE/'validation-marker.json').exists()

def progress(stage,todo):
    write(CASE/'oracle.json',{'expected':FIRST,'progress_only':True})
    value, elapsed = run(stage, [*scope(todo), '--turn-instance-id', f'v5-{stage}'], at=WORK, stage=stage)
    assert value['effects']['host_invoked']
    require_commit(value)
    assert value['effects']['quota_spent']
    state=todo_read(f'after-{stage}',todo)['todo']
    assert state['status']=='open' and state['title']==task(FIRST)
    rows=checked_model(stage,FIRST)
    print(stage,'real model used current selection, Todo remains open',flush=True)
    return {'elapsed_seconds':elapsed,'metrics':rows,'status':state['status'],'content_revision':state['content_revision']}

def continuation():
    state=read(CASE/'state.json')
    todo=state['todo_id']
    first=progress('first',todo)
    unchanged=progress('unchanged',todo)
    # Raw stdin includes per-Turn binding, so use the selected Todo revision to prove unchanged context.
    first_read=read(EVIDENCE/'first'/'host-request.json')
    second_read=read(EVIDENCE/'unchanged'/'host-request.json')
    def source(req):
        ctx=req['work_contract']['interaction_contract']['agent_channel']['work_context']
        return next(item for item in ctx['sources'] if item['source']=='selected_todo')['content']
    assert source(first_read)['todo']['title']==source(second_read)['todo']['title']==task(FIRST)
    assert first['content_revision']==unchanged['content_revision']
    assert cost()==2
    expected=todo_read('before-revision',todo)
    update,_=run('revise',['todo','update','--goal-id',GOAL,'--todo-id',todo,'--role','agent',
           '--agent-id',AGENT,'--claim-operation-id',state['claim_operation_id'],'--text',task(REVISED),
           '--update-operation-id','v5-notice-revision','--update-expected-provider-revision',expected['authority_read']['provider_revision']])
    current=todo_read('after-revision',todo)
    actual=current['todo']
    assert actual['title']==task(REVISED) and actual['status']=='open'
    assert actual.get('content_revision')!=expected['todo'].get('content_revision')
    write(CASE/'first-two.json',{'first':first,'unchanged':unchanged,'same_selected_source':True,
        'spends_before_revision':cost(),'previous_content_revision':expected['todo'].get('content_revision'),
        'current_content_revision':actual.get('content_revision')})
    print('published Todo update changed its authoritative content revision',flush=True)

def publish_bytes(path,contents):
    replacement=path.with_name(path.name+'.v5-control-replacement')
    fd=os.open(replacement,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
    with os.fdopen(fd,'wb') as out:
        out.write(contents)
    os.replace(replacement,path)

def wait_for_model_capture(process):
    deadline=time.monotonic()+100
    while time.monotonic()<deadline and process.poll() is None:
        source=EVIDENCE/'revised'/'model-metrics.json'
        guard=CASE/'validator-ready'
        if source.is_file() and guard.is_file():
            try:
                measured=read(source)
                key=measured['turn_key']
                journal=RUNTIME/'goals'/GOAL/'turns'/(key.removeprefix('sha256:')+'.json')
                saved=read(journal)
            except (FileNotFoundError,json.JSONDecodeError):
                time.sleep(0.06)
                continue
            if 'typed_result' in saved.get('completed_phases',[]):
                return key,journal,saved
        time.sleep(0.07)
    raise RuntimeError(f'model result was not durably captured before interruption, exit={process.poll()}')

def recovery():
    first_two=read(CASE/'first-two.json')
    state=read(CASE/'state.json')
    todo=state['todo_id']
    assert todo_read('before-fault',todo)['todo']['title']==task(REVISED) and cost()==2
    write(CASE/'oracle.json',{'expected':REVISED,'progress_only':False})
    (CASE/'validation-marker.json').unlink(missing_ok=True)
    pause=CASE/'pause-validator'
    pause.touch()
    with (LOG/'revised-interrupted.stdout').open('wb') as out, (LOG/'revised-interrupted.stderr').open('wb') as err:
        process=subprocess.Popen(command([*scope(todo),'--turn-instance-id','v5-revised']),cwd=WORK,
                                 env=env('revised',close=True),stdout=out,stderr=err,start_new_session=True)
        try:
            key,path,paused=wait_for_model_capture(process)
            assert paused['turn_key']==key and paused['host_attempt_count']==1
            assert not paused.get('quota_spend') and cost()==2
            validator_pid=int((CASE/'validator-ready').read_text())
            validator_argv=subprocess.check_output(['ps','-p',str(validator_pid),'-o','command='],text=True)
            assert str(LAB/'independent-check.py') in validator_argv and str(CASE/'oracle.json') in validator_argv
            revised=checked_model('revised',REVISED)
            assert revised['turn_key']==key
            revised_context=read(EVIDENCE/'revised'/'host-request.json')['work_contract']['interaction_contract']['agent_channel']['work_context']
            selected=next(item for item in revised_context['sources'] if item['source']=='selected_todo')['content']
            assert FIRST['evidence_ref'] not in json.dumps(selected)
            assert os.getpgid(process.pid)==process.pid
            if os.getpgid(validator_pid)!=process.pid:
                os.kill(validator_pid,signal.SIGKILL)
            os.killpg(process.pid,signal.SIGKILL)
            assert process.wait(timeout=12)==-signal.SIGKILL
        finally:
            if process.poll() is None:
                os.killpg(process.pid,signal.SIGKILL)
                process.wait(timeout=12)
            pause.unlink(missing_ok=True)
    assert not (CASE/'validation-marker.json').exists()
    assert cost()==2
    model_files=sorted(path.name for path in EVIDENCE.iterdir() if path.is_dir())
    assert model_files==['first','revised','unchanged']
    old_key=first_two['first']['metrics']['turn_key']
    old_path=RUNTIME/'goals'/GOAL/'turns'/(old_key.removeprefix('sha256:')+'.json')
    old_context=read(old_path)['plan']['work_contract']['interaction_contract']['agent_channel']['work_context']
    original=path.read_bytes()
    modified=json.loads(original)
    agent_context=modified['plan']['work_contract']['interaction_contract']['agent_channel']
    assert agent_context['work_context']!=old_context
    agent_context['work_context']=old_context
    publish_bytes(path,json.dumps(modified,ensure_ascii=False,separators=(',',':')).encode())
    try:
        rejected,_=run('stale-context-refusal',resume_scope(todo,key),at=WORK,expected=1,stage='stale-read')
        assert rejected['error']=='complete Turn decision content integrity mismatch',rejected.get('error')
        assert not any(rejected['effects'].values()) and cost()==2
        assert not (CASE/'validation-marker.json').exists()
    finally:
        publish_bytes(path,original)
    assert path.read_bytes()==original
    finish_trial()

def finish_trial():
    first_two=read(CASE/'first-two.json')
    state=read(CASE/'state.json')
    todo=state['todo_id']
    revised=checked_model('revised',REVISED)
    key=revised['turn_key']
    model_files=sorted(path.name for path in EVIDENCE.iterdir() if path.is_dir())
    assert model_files==['first','revised','unchanged']
    checkpoint=RUNTIME/'goals'/GOAL/'turns'/(key.removeprefix('sha256:')+'.json')
    original=read(checkpoint)
    assert original['turn_key']==key and original['host_attempt_count']==1
    assert 'typed_result' in original['completed_phases'] and not original.get('quota_spend')
    assert REVISED['evidence_ref'] in json.dumps(original['plan']['work_contract'])
    rejected=read(LOG/'stale-context-refusal.stdout')
    assert rejected['error']=='complete Turn decision content integrity mismatch'
    assert not any(rejected['effects'].values()) and cost()==2
    assert not (CASE/'validation-marker.json').exists()
    rewake,seconds=run('revised-resume',resume_scope(todo,key),at=WORK,stage='resume',close=True)
    require_commit(rewake)
    assert rewake['resume_turn_key']==key and rewake['effects']['host_invoked'] is False
    assert rewake['effects']['quota_spent'] and cost()==3
    assert read(CASE/'validation-marker.json')['observed']==REVISED
    current=todo_read('complete',todo)['todo']
    assert current['status']=='done'
    replay,replay_seconds=run('revised-replay',resume_scope(todo,key),at=WORK,stage='replay',close=True)
    assert replay['replayed'] and not any(replay['effects'].values()) and cost()==3
    assert model_files==sorted(path.name for path in EVIDENCE.iterdir() if path.is_dir())
    assert digest(WORK/'observation.json')==revised['model_response_sha256']
    authority=RUNTIME/'authority/sqlite-v0'
    sqlite=list(authority.glob('*.sqlite'))
    assert sqlite
    for db in sqlite:
        with sqlite3.connect(db.as_uri()+'?mode=ro',uri=True) as connection:
            assert connection.execute('PRAGMA quick_check').fetchone()==('ok',)
    proof={
        'observed_at':datetime.now(timezone.utc).isoformat(),'storage':state['selection'],
        'scope':{'goal':GOAL,'todo_id':todo,'runtime_host':'generic-cli','authority':'SQLite','handoff_mode':'hard_lease'},
        'same_todo':True,'independent_checks':3,'model_calls':3,
        'first_and_unchanged':first_two,'revised':revised,
        'crash_after_typed_result':{
            'signal':'SIGKILL','host_attempts':1,'spends_before_resume':2,
            'same_turn_resumed':True,'host_reinvoked':False,'resume_seconds':seconds,
            'resume_spent':1,'latest_todo_status':current['status'],
        },
        'stale_context':{'binding_rejected':True,'diagnostic':rejected['error'],'effects':rejected['effects']},
        'replay':{'seconds':replay_seconds,'additional_spend':0,'side_effects':replay['effects']},
        'sqlite_integrity':'ok',
    }
    write(CASE/'proof.json',proof)
    print('revised model input verified; stale revision rejected; restored original Turn; no re-inference',flush=True)

if sys.argv[2]=='init':
    initialize()
elif sys.argv[2]=='continue':
    continuation()
elif sys.argv[2]=='recover':
    recovery()
elif sys.argv[2]=='finish':
    finish_trial()
else:
    raise RuntimeError('unknown trial phase')
