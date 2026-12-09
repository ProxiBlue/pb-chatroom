"""Bulk ack from the dashboard grid: POST /api/threads/ack-bulk + the list page's checkboxes."""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from pb_chatroom.app import create_app
from pb_chatroom.settings import Settings
from pb_chatroom.store import init_schema
from pb_chatroom.store.threads import create_thread, get_thread_with_messages


@pytest.fixture
async def app_with_db(sqlite_path):
    await init_schema(sqlite_path)
    return create_app(Settings(db_path=sqlite_path))


@pytest.fixture
async def client(app_with_db):
    async with AsyncClient(transport=ASGITransport(app=app_with_db), base_url='http://test') as c:
        yield c


async def _open(client, subject, to='host', frm='container-a', to_participants=None):
    payload = {'subject': subject, 'body': 'hello'}
    if to_participants:
        payload['to_participants'] = to_participants
    else:
        payload['to'] = to
    r = await client.post('/api/threads', json=payload, headers={'X-PB-Chatroom-Participant': frm})
    assert r.status_code == 201, r.text
    return r.json()['id']


async def test_it_acks_every_selected_open_thread(client, sqlite_path):
    a = await _open(client, 'one')
    b = await _open(client, 'two')
    keep = await _open(client, 'not selected')
    r = await client.post('/api/threads/ack-bulk', json={'thread_ids': [a, b]})
    assert r.status_code == 200, r.text
    res = {x['thread_id']: x for x in r.json()['results']}
    assert res[a]['status'] == 'acked' and res[b]['status'] == 'acked'
    assert res[a]['acked_as'] == ['host']
    for tid, want in ((a, 'acked'), (b, 'acked'), (keep, 'open')):
        t = await get_thread_with_messages(sqlite_path, tid)
        assert t['status'] == want


async def test_it_records_the_ack_as_a_message_from_the_recipient(client, sqlite_path):
    a = await _open(client, 'one')
    await client.post('/api/threads/ack-bulk', json={'thread_ids': [a]})
    t = await get_thread_with_messages(sqlite_path, a)
    ack = t['messages'][-1]
    assert ack['kind'] == 'ack'
    assert ack['from_participant'] == 'host'
    assert ack['body'] == 'Acked from dashboard (bulk)'


async def test_it_closes_a_multi_recipient_thread_by_acking_for_every_recipient_still_owing(client, sqlite_path):
    a = await _open(client, 'broadcast', to_participants=['host', 'container-b'])
    # container-b already acked; only host still owes one
    r0 = await client.post(f'/api/threads/{a}/ack', json={'body': 'seen'},
                           headers={'X-PB-Chatroom-Participant': 'container-b'})
    assert r0.status_code == 200
    r = await client.post('/api/threads/ack-bulk', json={'thread_ids': [a]})
    res = r.json()['results'][0]
    assert res['status'] == 'acked'
    assert res['acked_as'] == ['host']
    assert (await get_thread_with_messages(sqlite_path, a))['status'] == 'acked'


async def test_it_reports_already_acked_and_unknown_threads_without_failing_the_rest(client, sqlite_path):
    a = await _open(client, 'one')
    b = await _open(client, 'two')
    await client.post('/api/threads/ack-bulk', json={'thread_ids': [a]})
    r = await client.post('/api/threads/ack-bulk',
                          json={'thread_ids': [a, '00000000-0000-0000-0000-000000000000', b]})
    res = [x['status'] for x in r.json()['results']]
    assert res == ['already-acked', 'not-found', 'acked']
    assert (await get_thread_with_messages(sqlite_path, b))['status'] == 'acked'


async def test_it_acks_a_thread_with_no_recipient_rows_as_its_root_recipient(client, sqlite_path):
    # threads made straight in the store (older data) have no thread_recipients rows
    t = await create_thread(sqlite_path, subject='legacy', created_by='alice', to_participant='bob', body='hi')
    r = await client.post('/api/threads/ack-bulk', json={'thread_ids': [t['id']]})
    res = r.json()['results'][0]
    assert res == {'thread_id': t['id'], 'status': 'acked', 'acked_as': ['bob']}


async def test_it_rejects_an_empty_selection(client):
    r = await client.post('/api/threads/ack-bulk', json={'thread_ids': []})
    assert r.status_code == 422


async def test_the_grid_has_a_checkbox_per_open_thread_and_an_ack_selected_button(client, sqlite_path):
    a = await _open(client, 'open one')
    b = await _open(client, 'closed one')
    await client.post('/api/threads/ack-bulk', json={'thread_ids': [b]})
    html = (await client.get('/')).text
    assert f'class="bulk-select" value="{a}"' in html
    assert f'value="{b}"' not in html
    assert 'id="bulk-ack"' in html
    assert 'id="bulk-all"' in html
    assert '/api/threads/ack-bulk' in html


async def test_the_grid_holds_the_auto_refresh_while_threads_are_selected(client):
    html = (await client.get('/')).text
    assert 'pbRefreshHold' in html
