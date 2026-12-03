from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from urllib.request import ProxyHandler, Request, build_opener

request_bytes=sys.stdin.buffer.read()
request=json.loads(request_bytes)
assert request['schema_version']=='loopx_turn_host_request_v1'
work=request['work_contract']
context=work['interaction_contract']['agent_channel']['work_context']
assert context['complete'] is True
sources=[row for row in context['sources'] if row['source']=='selected_todo']
assert len(sources)==1 and isinstance(sources[0]['content'],dict)
stage=os.environ['V5_CASE_STAGE']
scratch=Path(os.environ['V5_CASE_EVIDENCE'])
record=scratch/stage
record.mkdir(mode=0o700)
(record/'host-request.json').write_bytes(request_bytes)
context_json=json.dumps(context,ensure_ascii=False,separators=(',',':'))
prompt=(
    'Read the current managed work context JSON below. Find the source named selected_todo. '
    'In the selected Todo body, copy the value following EVIDENCE_REF and the value following DELIVERABLE. '
    'Output JSON with keys evidence_ref and deliverable. If there is no value, output MISSING for it. '
    'Use only this current context, including its current Todo body. No extra fields or prose.\n\n'
    + context_json
)
schema={
    'type':'object',
    'properties':{'evidence_ref':{'type':'string'},'deliverable':{'type':'string'}},
    'required':['evidence_ref','deliverable'],'additionalProperties':False,
}
payload={
    'model':'qwen3:0.6b','prompt':prompt,'format':schema,'stream':False,'think':False,
    'options':{'num_ctx':8192,'num_predict':120,'temperature':0,'seed':27},'keep_alive':'5m',
}
encoded=json.dumps(payload,ensure_ascii=False,separators=(',',':')).encode()
(record/'model-request.json').write_bytes(encoded)
opener=build_opener(ProxyHandler({}))
port=int(os.environ['V5_MODEL_PORT'])
with opener.open(Request(f'http://127.0.0.1:{port}/api/generate',data=encoded,
                         headers={'Content-Type':'application/json'}),timeout=50) as response:
    generation=json.load(response)
assert generation['done'] and generation['model']=='qwen3:0.6b' and generation.get('done_reason')=='stop'
parsed=json.loads(generation['response'])
assert set(parsed)==set(schema['required']) and all(isinstance(v,str) for v in parsed.values())
serialized=json.dumps(parsed,sort_keys=True).encode()+b'\n'
Path('observation.json').write_bytes(serialized)
(record/'model-result.json').write_bytes(serialized)
metrics={key:generation[key] for key in ('prompt_eval_count','eval_count','total_duration') if key in generation}
metrics.update({
    'request_sha256':sha256(request_bytes).hexdigest(),
    'work_context_sha256':sha256(context_json.encode()).hexdigest(),
    'model_prompt_sha256':sha256(prompt.encode()).hexdigest(),
    'model_prompt_utf8_bytes':len(prompt.encode()),
    'model_response_sha256':sha256(serialized).hexdigest(),
    'turn_key':request['turn_key'],
    'source_decision_hash':request.get('source_decision_hash'),
})
(record/'model-metrics.json').write_text(json.dumps(metrics)+'\n')
print(json.dumps({
    'schema_version':'loopx_turn_result_v0','turn_key':request['turn_key'],
    'result_kind':'validated_completion' if os.environ.get('V5_CLOSE_TASK')=='1' else 'validated_progress',
    'completed_phases':['host_execute','typed_result'],'classification':'observed_current_evidence_notice',
    'recommended_action':'Check the current evidence notice.',
    'next_action':'Read the independently checked notice.',
    'delivery_batch_scale':'single_surface','delivery_outcome':'outcome_progress',
    'vision_unchanged_reason':'The same release evidence task remains the objective.',
    'summary':'Read the current evidence notice from the work context.',
    'work_evidence':['artifact:observation.json'],'validation_evidence':['check:current-evidence-notice'],
}))
