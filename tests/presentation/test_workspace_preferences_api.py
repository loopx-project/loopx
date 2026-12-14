"""Production HTTP dispatch and a disposable runtime, never active Goal state."""
from contextlib import contextmanager
import http.client
import json
import os
import stat
import threading
import time
from urllib.parse import quote

import pytest

from loopx.chat_server import ChatHTTPServer, ChatRequestHandler
from loopx.presentation import workspace_preferences_api as api

PATH = '/api/chat/sidebar-goal-order'


@contextmanager
def server(root):
    instance = ChatHTTPServer(('127.0.0.1', 0), ChatRequestHandler)
    instance.runtime_root = root
    instance.verbose = False
    thread = threading.Thread(target=instance.serve_forever, daemon=True)
    thread.start()
    try:
        yield instance.server_address
    finally:
        instance.shutdown()
        instance.server_close()
        thread.join()


def request(address, method='GET', body=None, query='?source=%2Fstatus.json', origin=None):
    connection = http.client.HTTPConnection(*address, timeout=5)
    headers = {'Content-Type': 'application/json'}
    if origin:
        headers['Origin'] = origin
    connection.request(method, PATH + query, json.dumps(body) if body is not None else None, headers)
    response = connection.getresponse()
    result = response.status, json.loads(response.read())
    connection.close()
    return result


def test_order_survives_server_restart_and_new_port_without_goal_state(tmp_path):
    with server(tmp_path) as address:
        assert request(address) == (200, {'ok': True, 'order': None})
        assert request(address, 'POST', {'source': '/status.json', 'order': ['b', 'absent', 'a']}) == (200, {'ok': True, 'order': ['b', 'absent', 'a']})
        assert request(address, 'POST', {'source': 'remote', 'order': ['a', 'b']})[0] == 200
    with server(tmp_path) as restarted:
        assert request(restarted)[1]['order'] == ['b', 'absent', 'a']
        assert request(restarted, query='?source=remote')[1]['order'] == ['a', 'b']
        # Migrating a second tab's stale browser cache cannot replace durable data.
        assert request(restarted, 'POST', {'source': '/status.json', 'order': ['a'], 'only_if_absent': True})[1]['order'] == ['b', 'absent', 'a']
        assert request(restarted, 'POST', {'source': '/status.json', 'order': []})[1]['order'] == []
    assert not (tmp_path / 'goals').exists()
    assert not (tmp_path / 'machine').exists()


@pytest.mark.parametrize('body', [
    {}, {'source': '', 'order': []}, {'source': '   ', 'order': []},
    {'source': '/status.json\x00', 'order': []}, {'source': '/status.json\n', 'order': []},
    {'source': '/status.json', 'order': ['a', 1]},
    {'source': 'local', 'order': 'a'}, {'source': 'local', 'order': ['a', 'a']},
    {'source': 'local', 'order': ['']}, {'source': 'local', 'order': ['   ']},
    {'source': 'local', 'order': ['goal\x00id']}, {'source': 'local', 'order': ['goal\nid']},
    {'source': 'local', 'order': [], 'only_if_absent': 'true'},
    {'source': 'local', 'order': [], 'goal_id': 'forbidden'},
])
def test_invalid_writes_do_not_create_preferences(tmp_path, body):
    with server(tmp_path) as address:
        assert request(address, 'POST', body)[0] == 400
        assert request(address)[1]['order'] is None


def test_source_with_embedded_spaces_is_preserved_and_blank_query_is_rejected(tmp_path):
    source = '/my workspace/status.json'
    with server(tmp_path) as address:
        assert request(address, query='?source=%20%20%20')[0] == 400
        assert request(address, query='?source=ok%00bad')[0] == 400
        assert request(address, 'POST', {'source': source, 'order': ['goal-1']}) == (
            200, {'ok': True, 'order': ['goal-1']},
        )
        assert request(address, query=f'?source={quote(source, safe="")}') == (
            200, {'ok': True, 'order': ['goal-1']},
        )


def test_corrupt_preferences_are_not_silently_overwritten(tmp_path):
    folder = tmp_path / 'presentation'
    folder.mkdir()
    path = folder / 'sidebar-goal-order-v1.json'
    path.write_text('{broken')
    with server(tmp_path) as address:
        assert request(address)[0] == 503
        assert request(address, 'POST', {'source': '/status.json', 'order': ['a']})[0] == 503
    assert path.read_text() == '{broken'


def test_origin_and_query_boundaries(tmp_path):
    with server(tmp_path) as address:
        assert request(address, 'POST', {'source': 'local', 'order': ['a']}, origin='https://example.com')[0] == 403
        for query in ['', '?source=a&source=b', '?source=a&goal_id=x']:
            assert request(address, query=query)[0] == 400


def test_write_failure_keeps_last_complete_order(tmp_path, monkeypatch):
    with server(tmp_path) as address:
        assert request(address, 'POST', {'source': 'local', 'order': ['a', 'b']}) == (200, {'ok': True, 'order': ['a', 'b']})
        def fail(*args, **kwargs):
            raise OSError('Private path must not appear in response')
        monkeypatch.setattr(api, 'atomic_write_json', fail)
        status, result = request(address, 'POST', {'source': 'local', 'order': ['b', 'a']})
        assert status == 503
        assert 'Private path' not in json.dumps(result)
        assert request(address, query='?source=local')[1]['order'] == ['a', 'b']


@pytest.mark.skipif(not hasattr(os, 'mkfifo'), reason='POSIX FIFOs are required')
def test_fifo_preference_store_fails_closed_without_blocking(tmp_path):
    folder = tmp_path / 'presentation'
    folder.mkdir()
    path = folder / 'sidebar-goal-order-v1.json'
    os.mkfifo(path)
    with server(tmp_path) as address:
        started = time.monotonic()
        get_status, get_body = request(address)
        post_status, post_body = request(address, 'POST', {'source': '/status.json', 'order': ['a']})
        assert time.monotonic() - started < 2.0
    assert get_status == 503
    assert post_status == 503
    assert str(tmp_path) not in json.dumps(get_body) + json.dumps(post_body)
    assert stat.S_ISFIFO(path.lstat().st_mode)


def test_non_regular_oversized_and_invalid_utf8_preference_stores_fail_closed(tmp_path):
    folder = tmp_path / 'presentation'
    folder.mkdir()
    path = folder / 'sidebar-goal-order-v1.json'

    # Directory in place of store
    path.mkdir()
    with server(tmp_path) as address:
        assert request(address)[0] == 503
        assert request(address, 'POST', {'source': '/status.json', 'order': ['a']})[0] == 503
    path.rmdir()

    # Dangling symlink in place of store must not be treated as empty or overwritten
    if hasattr(os, 'symlink'):
        path.symlink_to(tmp_path / 'missing-target.json')
        with server(tmp_path) as address:
            assert request(address)[0] == 503
            assert request(address, 'POST', {'source': '/status.json', 'order': ['a']})[0] == 503
        assert path.is_symlink()
        path.unlink()

    # Invalid UTF-8 bytes
    path.write_bytes(b'\xff\xfe\xfd')
    with server(tmp_path) as address:
        assert request(address)[0] == 503
        assert request(address, 'POST', {'source': '/status.json', 'order': ['a']})[0] == 503
    assert path.read_bytes() == b'\xff\xfe\xfd'

    # Oversized file (> MAX_PREFERENCES_BYTES)
    path.write_bytes(b' ' * (api.MAX_PREFERENCES_BYTES + 16))
    with server(tmp_path) as address:
        assert request(address)[0] == 503
        assert request(address, 'POST', {'source': '/status.json', 'order': ['a']})[0] == 503


def test_preference_source_count_and_storage_byte_caps_are_enforced(tmp_path, monkeypatch):
    monkeypatch.setattr(api, 'MAX_PREFERENCE_SOURCES', 2)
    with server(tmp_path) as address:
        assert request(address, 'POST', {'source': 's1', 'order': ['g1']})[0] == 200
        assert request(address, 'POST', {'source': 's2', 'order': ['g2']})[0] == 200
        # Updating an existing source still works at the cap.
        assert request(address, 'POST', {'source': 's1', 'order': ['g1', 'g3']}) == (
            200, {'ok': True, 'order': ['g1', 'g3']},
        )
        # Adding a third distinct source fails with HTTP 400 and preserves existing entries.
        status, body = request(address, 'POST', {'source': 's3', 'order': ['g4']})
        assert status == 400
        assert 'Too many' in json.dumps(body)
        assert request(address, query='?source=s1')[1]['order'] == ['g1', 'g3']
        assert request(address, query='?source=s3')[1]['order'] is None

    # Storage byte cap rejects oversized writes without corrupting existing store.
    monkeypatch.setattr(api, 'MAX_PREFERENCES_BYTES', 80)
    with server(tmp_path) as address:
        status, body = request(address, 'POST', {'source': 's2', 'order': ['goal-' + 'x' * 60]})
        assert status == 400
        assert 'storage limit' in json.dumps(body)
        assert request(address, query='?source=s2')[1]['order'] == ['g2']
