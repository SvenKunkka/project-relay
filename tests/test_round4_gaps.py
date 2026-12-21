"""Regression locks for the 2026-12-21 01:38 retest counterexamples."""

from datetime import timedelta
import hashlib
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

from project_relay.adapters import BOT_OPEN_ID
from project_relay.clock import DEMO_NOW
from project_relay.errors import PmError
from project_relay.http import serve
from project_relay.service import Service

os.environ.setdefault('PM_ENCRYPT_KEY', 'sample-encrypt-key')
os.environ.setdefault('PM_VERIFY_TOKEN', 'sample-verify-token')

Grove_QUESTION = '请用一句话告诉我 Grove HE 最新进度，并附上证据。'
OLD_REPLY = '旧候选正文，样品参数沿用上一版'


def fresh(now=None):
    directory = tempfile.TemporaryDirectory()
    service = Service(Path(directory.name) / 'pm.sqlite3', now=now)
    return directory, service


def post(service, nonce, text, sender='ou_sample_wu', chat='oc_sample_grove', kind='group',
         mention=False, parent=None, message_id=None):
    message = {
        'content': json.dumps({'text': text}, ensure_ascii=False),
        'chat_type': kind,
        'chat_id': chat,
        'message_id': message_id or 'm-' + nonce,
        'mentions': [{'id': {'open_id': BOT_OPEN_ID}, 'name': 'Project Relay'}] if mention else [],
    }
    if parent:
        message['parent_id'] = parent
    payload = {
        'header': {
            'event_id': 'evt-' + nonce,
            'event_type': 'im.message.receive_v1',
            'token': 'sample-verify-token',
        },
        'event': {'message': message, 'sender': {'sender_id': {'open_id': sender}}},
    }
    raw = json.dumps(payload, ensure_ascii=False)
    stamp = str(int(service.now().timestamp()))
    signature = hashlib.sha256((stamp + nonce + 'sample-encrypt-key' + raw).encode()).hexdigest()
    return service.accept_event({
        'X-Lark-Request-Timestamp': stamp,
        'X-Lark-Request-Nonce': nonce,
        'X-Lark-Signature': signature,
    }, raw)


class Round4Gaps(unittest.TestCase):
    def setUp(self):
        self.clock = {'at': DEMO_NOW}
        self.directory, self.service = fresh(lambda: self.clock['at'])
        self.lin = self.service.login('lin')['token']
        self.zhou = self.service.login('zhou')['token']

    def tearDown(self):
        self.service.close()
        self.directory.cleanup()

    def count(self, sql, args=()):
        with self.service.store.lock:
            return self.service.store.conn.execute(sql, args).fetchone()[0]

    def cell(self, sql, args=()):
        with self.service.store.lock:
            return self.service.store.conn.execute(sql, args).fetchone()[0]

    def wait_until(self, predicate, seconds=3):
        deadline = time.time() + seconds
        while time.time() < deadline:
            if predicate():
                return True
            time.sleep(0.05)
        return False

    def g6_receipt(self):
        self.service.converse(self.zhou, '创建跟进 Grove HE 每天 09:30')
        preview = self.service.preview(self.zhou, 'g6')
        return self.service.confirm(self.zhou, preview['id'], 'copy')

    def test_old_candidate_cannot_overwrite_a_newer_note(self):
        copied = self.g6_receipt()
        post(self.service, 'y04', OLD_REPLY, parent=copied['receipt_id'], message_id='om-old')
        pending = [item for item in self.service.project(self.zhou, 'g6')['pending']
                   if item['status'] == 'needs_confirm'][0]
        self.assertEqual(self.cell(
            'SELECT project_revision FROM previews WHERE id = ?', (pending['id'],),
        ), 1)
        saved = self.service.writeback(self.zhou, 'g6', 1, {'note': '复验未通过 N-922'})
        self.assertEqual(saved['revision'], 2)
        with self.assertRaises(PmError) as blocked:
            self.service.confirm(self.zhou, pending['id'], 'copy')
        self.assertEqual(blocked.exception.status, 409)
        self.assertIn('版本 1', str(blocked.exception))
        self.assertIn('版本 2', str(blocked.exception))
        self.assertIn('重新核对', str(blocked.exception))
        project = self.service.project(self.zhou, 'g6')
        self.assertEqual(project['project']['note'], '复验未通过 N-922')
        self.assertEqual(project['project']['revision'], 2)
        self.assertTrue(any(item['id'] == pending['id'] and item['status'] == 'needs_confirm'
                            for item in project['pending']))
        with self.assertRaises(PmError) as foreign:
            self.service.confirm(self.lin, pending['id'], 'copy')
        self.assertEqual(foreign.exception.status, 404)
        self.assertEqual(self.service.project(self.zhou, 'g6')['project']['note'], '复验未通过 N-922')
        renewed = post(self.service, 'y04b', '复核后的新备注 N-923', parent=copied['receipt_id'], message_id='om-new')
        self.assertTrue(renewed['applied'])
        fresh_id = [item['id'] for item in self.service.project(self.zhou, 'g6')['pending']
                    if item['message_id'] == 'om-new'][0]
        confirmed = self.service.confirm(self.zhou, fresh_id, 'copy')
        self.assertEqual(confirmed['status'], 'confirmed')
        self.assertEqual(self.service.project(self.zhou, 'g6')['project']['note'], '复核后的新备注 N-923')
        self.assertEqual(self.service.project(self.zhou, 'g6')['project']['revision'], 3)

    def test_expired_candidate_is_rejected_for_confirm_and_close(self):
        self.clock['at'] = DEMO_NOW.replace(minute=1)
        copied = self.g6_receipt()
        post(self.service, 'y05', OLD_REPLY, parent=copied['receipt_id'], message_id='om-expire')
        pending = [item for item in self.service.project(self.zhou, 'g6')['pending']
                   if item['status'] == 'needs_confirm'][0]
        self.clock['at'] = DEMO_NOW.replace(minute=6)
        before = self.service.project(self.zhou, 'g6')['project']
        with self.assertRaises(PmError) as expired:
            self.service.confirm(self.zhou, pending['id'], 'copy')
        self.assertEqual(expired.exception.status, 409)
        self.assertIn('过期', str(expired.exception))
        self.assertIn('重新核对', str(expired.exception))
        with self.assertRaises(PmError) as closed:
            self.service.confirm(self.zhou, pending['id'], 'close')
        self.assertEqual(closed.exception.status, 409)
        project = self.service.project(self.zhou, 'g6')
        self.assertEqual(project['project']['note'], before['note'])
        self.assertEqual(project['project']['revision'], before['revision'])
        self.assertEqual(project['pending'][0]['status'], 'needs_confirm')

    def test_unconfirmed_preview_does_not_block_the_next_day(self):
        self.service.converse(self.zhou, '创建跟进 Grove HE 每天 09:30')
        self.clock['at'] = DEMO_NOW.replace(minute=30)
        self.assertTrue(self.wait_until(lambda: self.count(
            "SELECT COUNT(*) FROM previews WHERE project_id = 'g6'"
        ) == 1))
        self.clock['at'] = DEMO_NOW.replace(minute=33)
        time.sleep(0.4)
        self.assertEqual(self.count("SELECT COUNT(*) FROM previews WHERE project_id = 'g6'"), 1)
        self.assertTrue(self.cell("SELECT next_run_at FROM plans WHERE project_id = 'g6'").startswith(
            '2026-12-21T09:30:00'))
        self.clock['at'] = DEMO_NOW + timedelta(days=1, minutes=31)
        self.assertTrue(self.wait_until(lambda: self.count(
            "SELECT COUNT(*) FROM previews WHERE project_id = 'g6' AND occurrence LIKE '2026-12-22%'"
        ) == 1))
        self.assertEqual(self.count(
            "SELECT COUNT(*) FROM previews WHERE project_id = 'g6' AND occurrence LIKE '2026-12-21%'"
        ), 1)
        self.assertTrue(self.cell("SELECT next_run_at FROM plans WHERE project_id = 'g6'").startswith(
            '2026-12-22T09:30:00'))
        self.assertIsNone(self.cell("SELECT last_checked_at FROM plans WHERE project_id = 'g6'"))
        self.assertEqual(self.service.im.network_calls, 0)
        self.assertEqual(self.count("SELECT COUNT(*) FROM receipts"), 0)
        self.clock['at'] = DEMO_NOW + timedelta(days=1, minutes=40)
        time.sleep(0.4)
        self.assertEqual(self.count(
            "SELECT COUNT(*) FROM previews WHERE project_id = 'g6' AND occurrence LIKE '2026-12-22%'"
        ), 1)

    def test_mixed_revision_keeps_a_cursor_per_project(self):
        first = self.service.sync_sheet(self.zhou, 'sheet', [{
            'row_id': 'R-g6', 'project_name': 'Grove HE', 'note': '周组十',
        }], 'set-10')
        self.assertEqual(first['applied'], 1)
        mixed = self.service.sync_sheet(self.lin, 'sheet', [
            {'row_id': 'R-c104', 'project_name': 'Cedar 104', 'note': '林组五一'},
            {'row_id': 'R-g6b', 'project_name': 'Grove HE', 'note': '不应写入'},
        ], 'set-51')
        self.assertEqual(mixed['applied'], 1)
        self.assertEqual(mixed['skipped'], 1)
        self.assertNotEqual(mixed['revision'], 'set-51')
        later = self.service.sync_sheet(self.zhou, 'sheet', [{
            'row_id': 'R-g6', 'project_name': 'Grove HE', 'note': '周组十一',
        }], 'set-11')
        self.assertEqual(later['applied'], 1)
        self.assertEqual(self.service.project(self.zhou, 'g6')['project']['note'], '周组十一')
        self.assertNotIn('不应写入', self.service.project(self.zhou, 'g6')['project']['note'])
        self.assertEqual(self.service.project(self.lin, 'c104')['project']['note'], '林组五一')
        older = self.service.sync_sheet(self.lin, 'sheet', [{
            'row_id': 'R-c104', 'project_name': 'Cedar 104', 'note': '更旧',
        }], 'set-20')
        self.assertEqual(older['applied'], 0)
        self.assertEqual(older['skipped'], 1)
        self.assertEqual(self.service.project(self.lin, 'c104')['project']['note'], '林组五一')
        self.assertEqual(self.service.project(self.zhou, 'g6')['project']['note'], '周组十一')

    def test_hyphenated_model_is_not_the_base_model(self):
        he = self.service.ask(self.zhou, 'Grove HE-Max 最新进度')
        self.assertEqual(he['items'], [])
        self.assertIn('型号不符', he['note'])
        self.assertNotIn('磁轴', json.dumps(he, ensure_ascii=False))
        carbon = self.service.ask(self.lin, 'Cedar 104-Pro 最新进度')
        self.assertEqual(carbon['items'], [])
        self.assertIn('型号不符', carbon['note'])
        self.assertNotIn('包装', json.dumps(carbon, ensure_ascii=False))
        spaced = self.service.ask(self.zhou, 'Grove HE Max 最新进度')
        self.assertEqual(spaced['items'], [])
        self.assertIn('型号不符', spaced['note'])
        digits = self.service.ask(self.lin, 'Cedar 1040 最新进度')
        self.assertEqual(digits['items'], [])
        self.assertIn('型号不符', digits['note'])
        compact = self.service.ask(self.lin, 'Cedar87目前到哪一步了？')
        self.assertEqual(
            [item['project'] for item in compact['items'] if item['kind'] == 'progress'],
            ['Cedar 87'],
        )
        family = self.service.ask(self.lin, 'Cedar 进度')
        names = {item['project'] for item in family['items']}
        self.assertIn('Cedar 87', names)
        self.assertIn('Cedar 104', names)

    def test_confirmed_node_does_not_keep_a_stale_today(self):
        saved = self.service.writeback(self.zhou, 'g6', 1, {
            'node_id': 'g6-sample', 'node_status': 'done', 'due_on': '2026-12-27',
        })
        self.assertEqual(saved['revision'], 2)
        node = next(item for item in self.service.project(self.zhou, 'g6')['nodes'] if item['id'] == 'g6-sample')
        self.assertEqual(node['status'], 'done')
        self.assertEqual(node['due_on'], '2026-12-27')
        self.assertFalse(node['due_phrase'])
        self.assertIn('参数未回', self.service.project(self.zhou, 'g6')['project']['note'])
        answer = self.service.ask(self.zhou, Grove_QUESTION)
        blob = json.dumps(answer, ensure_ascii=False)
        self.assertIn('已完成', blob)
        self.assertIn('2026-12-27', blob)
        self.assertNotIn('今天', blob)
        proof = self.service.evidence(self.zhou, answer['items'][0]['evidence_url'].rsplit('/', 1)[-1])
        self.assertIn('已完成', proof['quote'])
        self.assertIn('2026-12-27', proof['quote'])
        self.assertNotIn('今天', proof['quote'])

    def test_open_node_preview_uses_the_absolute_date(self):
        self.service.writeback(self.zhou, 'g6', 1, {
            'node_id': 'g6-sample', 'node_status': 'partial', 'due_on': '2026-12-27',
        })
        self.service.converse(self.zhou, '创建跟进 Grove HE 每天 09:30')
        body = self.service.preview(self.zhou, 'g6')['body']
        self.assertIn('部分完成', body)
        self.assertIn('2026-12-27', body)
        self.assertNotIn('今天', body)


class Round4Http(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.server = serve(Path(self.directory.name) / 'pm.sqlite3', 0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.server.server_address[1]

    def tearDown(self):
        self.server.shutdown()
        self.server.service.close()
        self.server.server_close()
        self.directory.cleanup()

    def request(self, path, payload=None, token=None, method=None):
        data = None if payload is None else json.dumps(payload).encode()
        request = urllib.request.Request(
            'http://127.0.0.1:%s%s' % (self.port, path), data=data, method=method)
        request.add_header('Content-Type', 'application/json')
        if token:
            request.add_header('Authorization', 'Bearer ' + token)
        try:
            with urllib.request.urlopen(request) as response:
                return response.status, json.loads(response.read().decode())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode())

    def test_conflict_message_reaches_the_confirm_response(self):
        service = self.server.service
        zhou = service.login('zhou')['token']
        service.converse(zhou, '创建跟进 Grove HE 每天 09:30')
        preview = service.preview(zhou, 'g6')
        copied = service.confirm(zhou, preview['id'], 'copy')
        post(service, 'http-y04', OLD_REPLY, parent=copied['receipt_id'], message_id='om-http')
        pending = [item for item in service.project(zhou, 'g6')['pending']
                   if item['status'] == 'needs_confirm'][0]
        status, written = self.request('/api/writeback', {
            'project_id': 'g6', 'expected_revision': 1, 'patch': {'note': '复验未通过 N-922'},
        }, zhou)
        self.assertEqual(status, 200)
        self.assertEqual(written['revision'], 2)
        status, denied = self.request('/api/follow/confirm', {
            'preview_id': pending['id'], 'mode': 'copy',
        }, zhou)
        self.assertEqual(status, 409)
        self.assertIn('重新核对', denied['error'])
        self.assertIn('版本 1', denied['error'])
        self.assertIn('版本 2', denied['error'])
        status, detail = self.request('/api/projects/g6', token=zhou)
        self.assertEqual(status, 200)
        self.assertEqual(detail['project']['note'], '复验未通过 N-922')
        self.assertEqual(detail['project']['revision'], 2)


if __name__ == '__main__':
    unittest.main()
