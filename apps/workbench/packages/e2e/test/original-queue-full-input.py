"""Packaged original conversation editing with synthetic SQLite Core inputs."""
import importlib
import json
import os
import subprocess
import sys
import threading

import pytest

from loopx.chat.server import ChatHTTPServer, ChatRequestHandler
from pathlib import Path

ROOT = Path(__file__).resolve().parents[5]
sys.path.insert(0, str(ROOT / 'tests'))
host = importlib.import_module('test_native_steward_turn_host')

steward = host.steward
_module_sqlite_runtime = host._module_sqlite_runtime

@pytest.mark.parametrize('width', [1280, 390])
def test_complete_queued_input(steward, tmp_path, monkeypatch, width):
    _, session, actor, _, _, capture = host.managed_fixture(steward, tmp_path, monkeypatch, 'sqlite')
    store, runtime = steward[:2]
    sid = session['session_id']
    active, _ = runtime.submit_turn(session_id=sid, client_turn_id='held-browser', message='wait for steer',
        work_dir=Path(session['managed_workspace_path']), objective='Synthetic queued editing')
    text = 'Keep every acceptance detail. ' * 25 + 'END OF ORIGINAL'
    rows = []
    for i in range(2):
        turn, _ = store.create_queued_turn(sid, client_turn_id=f'queued-{i}',
            message=text if i == 0 else f'Other queued instruction {i}', origin='web',
            goal_instance_id=session.get('goal_instance_id'))
        rows.append(turn['turn_id'])
    for i in range(25):
        store.append_message(sid, role='agent', text=f'Synthetic ongoing progress {i}', turn_id=active['turn_id'])
    posts = []
    class Handler(ChatRequestHandler):
        def do_POST(self):
            posts.append(self.path)
            super().do_POST()

        def do_GET(self):
            if self.path == '/fixture/input':
                self._send_json({'turn': store.load_turn(sid, rows[0]), 'posts': posts})
                return
            if self.path.startswith('/status.json'):
                self._send_json({'goal_filter':actor['goal_id'], 'run_history':{'goals':[{
                    'id':actor['goal_id'], 'display_name':'Queued requirements', 'status':'active','activation_state':'active',
                    'coordination':{'registered_agents':[actor['agent_id']]}}]}, 'attention_queue':{'items':[]}})
                return
            super().do_GET()
    server = ChatHTTPServer(('127.0.0.1',0), Handler)
    server.chat_store, server.runtime_controller = store,runtime
    server.runtime_root, server.registry_path = runtime.coordination_runtime_root,runtime.registry_path
    server.runtime_root_override = store.root.parent
    server.action_service = steward[3].core.actions
    server.scan_roots, server.limit = [],10
    server.selected_goal_id,server.verbose = actor['goal_id'],False
    thread = threading.Thread(target=server.serve_forever,daemon=True)
    thread.start()
    manifest = tmp_path/'fixture.json'
    manifest.write_text(json.dumps({'core':f'http://127.0.0.1:{server.server_port}',
        'width':width, 'goal':actor['goal_id'],'agent':actor['agent_id'],'session':sid,'first':rows[0],'text':text}))
    try:
        result = subprocess.run(['node',str(Path(__file__).with_suffix('.mjs')),str(manifest)],
            cwd=ROOT,capture_output=True,text=True,timeout=180,env={**os.environ,'TMPDIR':'/tmp'})
        print(result.stdout)
        assert result.returncode == 0,result.stdout+result.stderr
        assert store.load_turn(sid,rows[0])['message'] == text + ' Updated ending.'
        assert posts == [f'/api/chat/sessions/{sid}/queue/{rows[0]}/input']
        assert store.load_turn(sid, rows[1])['message'] == 'Other queued instruction 1'
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
