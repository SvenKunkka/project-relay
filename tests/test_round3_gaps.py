"""Regression locks for the 11 gaps in the 2026-12-21 01:06 retest."""

from datetime import timedelta
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time
import unittest

from project_relay.adapters import BOT_OPEN_ID
from project_relay.clock import DEMO_NOW, wall_now
from project_relay.errors import PmError
from project_relay.http import serve
from project_relay.service import Service

os.environ.setdefault('PM_ENCRYPT_KEY', 'sample-encrypt-key')
os.environ.setdefault('PM_VERIFY_TOKEN', 'sample-verify-token')

Grove_QUESTION = '请用一句话告诉我 Grove HE 最新进度，并附上证据。'
REPLY = 'Grove HE S-518 参数已复核，12月27日确认样品'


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


class Round3Gaps(unittest.TestCase):
    def setUp(self):
        self.clock = {'at': DEMO_NOW}
        self.directory, self.service = fresh(lambda: self.clock['at'])
        self.lin = self.service.login('lin')['token']
        self.zhou = self.service.login('zhou')['token']
        self.chen = self.service.login('chen')['token']

    def tearDown(self):
        self.service.close()
        self.directory.cleanup()

    def count(self, sql, args=()):
        with self.service.store.lock:
            return self.service.store.conn.execute(sql, args).fetchone()[0]

    def wait_until(self, predicate, seconds=2):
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

    def test_unauthorized_sync_does_not_move_cursor(self):
        denied = self.service.sync_sheet(self.chen, 'sheet', [{
            'row_id': 'R-803', 'project_name': 'Fern 456', 'note': '无权批次',
        }], '51')
        self.assertEqual(denied['skipped'], 1)
        self.assertEqual(denied['applied'], 0)
        self.assertNotEqual(denied['revision'], '51')
        applied = self.service.sync_sheet(self.zhou, 'sheet', [{
            'row_id': 'R-803', 'project_name': 'Fern 456', 'note': '合法14',
        }], '14')
        self.assertEqual(applied['applied'], 1)
        self.assertEqual(self.service.project(self.zhou, 'f456')['project']['note'], '合法14')

    def test_longer_model_is_not_a_shorter_project(self):
        he = self.service.ask(self.zhou, 'Grove HE Max 最新进度')
        self.assertEqual(he['items'], [])
        self.assertIn('型号不符', he['note'])
        self.assertNotIn('磁轴', json.dumps(he, ensure_ascii=False))
        carbon = self.service.ask(self.lin, 'Cedar 1040 最新进度')
        self.assertEqual(carbon['items'], [])
        self.assertIn('型号不符', carbon['note'])
        self.assertNotIn('包装', json.dumps(carbon, ensure_ascii=False))
        compact = self.service.ask(self.lin, 'Cedar87目前到哪一步了？')
        self.assertEqual([item['project'] for item in compact['items'] if item['kind'] == 'progress'], ['Cedar 87'])

    def test_candidate_confirm_reject_and_close(self):
        copied = self.g6_receipt()
        post(self.service, 'x05', REPLY, parent=copied['receipt_id'], message_id='om-s518')
        pending = [item for item in self.service.project(self.zhou, 'g6')['pending'] if item['status'] == 'needs_confirm']
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]['message_id'], 'om-s518')
        rejected = post(self.service, 'x05b', '另一条待拒绝', parent=copied['receipt_id'], message_id='om-no')
        self.assertTrue(rejected['applied'])
        second = [item for item in self.service.project(self.zhou, 'g6')['pending']
                  if item['status'] == 'needs_confirm' and item['message_id'] == 'om-no'][0]
        self.service.confirm(self.zhou, second['id'], 'reject')
        closed = post(self.service, 'x05c', '另一条待结案', parent=copied['receipt_id'], message_id='om-close')
        self.assertTrue(closed['applied'])
        third = [item for item in self.service.project(self.zhou, 'g6')['pending']
                 if item['message_id'] == 'om-close'][0]
        self.service.confirm(self.zhou, third['id'], 'close')
        saved = self.service.confirm(self.zhou, pending[0]['id'], 'copy')
        self.assertEqual(saved['status'], 'confirmed')
        self.assertEqual(saved['message_id'], 'om-s518')
        project = self.service.project(self.zhou, 'g6')
        self.assertEqual(project['project']['note'], REPLY)
        self.assertFalse(any(item['status'] == 'needs_confirm' for item in project['pending']))
        evidence = self.service.evidence(self.zhou, project['evidence'][-1]['id'])
        self.assertEqual(evidence['message_id'], 'om-s518')
        self.assertIn(REPLY, evidence['quote'])

    def test_manual_writeback_resolves_candidate_and_keeps_message_id(self):
        copied = self.g6_receipt()
        post(self.service, 'x07', REPLY, parent=copied['receipt_id'], message_id='om-s518')
        current = self.service.project(self.zhou, 'g6')['project']['revision']
        self.service.writeback(self.zhou, 'g6', current, {'note': REPLY})
        detail = self.service.project(self.zhou, 'g6')
        self.assertFalse(any(item['status'] == 'needs_confirm' for item in detail['pending']))
        evidence = self.service.evidence(self.zhou, detail['evidence'][-1]['id'])
        self.assertEqual(evidence['message_id'], 'om-s518')
        asked = json.dumps(self.service.ask(self.zhou, Grove_QUESTION), ensure_ascii=False)
        self.assertIn(REPLY, asked)
        self.assertIn(evidence['id'], asked)

    def test_restore_removes_revoked_evidence_from_answers(self):
        current = self.service.project(self.zhou, 'g6')['project']['revision']
        saved = self.service.writeback(self.zhou, 'g6', current, {'note': REPLY})
        before = self.service.ask(self.zhou, Grove_QUESTION)
        evidence_id = before['items'][0]['evidence_url'].rsplit('/', 1)[-1]
        self.assertIn('S-518', before['items'][0]['quote'])
        self.service.restore(self.zhou, saved['audit_id'], saved['revision'])
        restored = self.service.project(self.zhou, 'g6')['project']
        self.assertIn('参数未回', restored['note'])
        again = json.dumps(self.service.ask(self.zhou, Grove_QUESTION), ensure_ascii=False)
        self.assertNotIn('S-518', again)
        proof = self.service.evidence(self.zhou, evidence_id)
        self.assertTrue(proof['revoked'])
        self.assertNotIn('S-518', json.dumps(proof, ensure_ascii=False))
        self.assertIn('撤销', proof['quote'])

    def test_other_project_reply_is_not_a_candidate(self):
        copied = self.g6_receipt()
        text = 'Fern 456 冻结已完成，非 Grove 项目'
        held = post(self.service, 'x09', text, parent=copied['receipt_id'], message_id='om-cross')
        self.assertTrue(held['applied'])
        pending = json.dumps(self.service.project(self.zhou, 'g6')['pending'], ensure_ascii=False)
        self.assertNotIn(text, pending)
        self.assertNotIn('冻结已完成', self.service.project(self.zhou, 'g6')['project']['note'])
        self.assertNotIn('冻结已完成', self.service.project(self.zhou, 'f456')['project']['note'])

    def test_receipt_from_another_group_is_not_stored(self):
        copied = self.g6_receipt()
        text = '借用 Grove 回执号的 Fern 456 群消息'
        held = post(self.service, 'x10', text, chat='oc_sample_fern', parent=copied['receipt_id'], message_id='om-wrong')
        self.assertFalse(held['applied'])
        self.assertEqual(held['reason'], 'ignored_not_mentioned')
        f456 = json.dumps(self.service.project(self.zhou, 'f456')['chat'], ensure_ascii=False)
        g6 = json.dumps(self.service.project(self.zhou, 'g6'), ensure_ascii=False)
        self.assertNotIn(text, f456)
        self.assertNotIn('om-wrong', g6)
        self.assertFalse(any(item['status'] == 'needs_confirm' for item in self.service.project(self.zhou, 'g6')['pending']))

    def test_same_timestamp_message_blocks_old_preview(self):
        self.service.converse(self.zhou, '创建跟进 Grove HE 每天 09:30')
        preview = self.service.preview(self.zhou, 'g6')
        with self.service.store.lock:
            created = self.service.store.conn.execute(
                'SELECT created_at FROM previews WHERE id = ?', (preview['id'],),
            ).fetchone()['created_at']
        self.service.sync_chat(self.zhou, 'oc_sample_grove', [{
            'message_id': 'om-same', 'text': '同一时刻的新回复', 'sent_at': created,
        }])
        with self.assertRaises(PmError) as blocked:
            self.service.confirm(self.zhou, preview['id'], 'copy')
        self.assertEqual(blocked.exception.status, 409)
        self.assertEqual(self.count("SELECT COUNT(*) FROM receipts WHERE status = 'copy'"), 0)

    def test_string_permission_failure_is_not_a_send(self):
        self.service.converse(self.zhou, '创建跟进 Grove HE 每天 09:30')
        self.service.set_send_grant(self.zhou, True)
        preview = self.service.preview(self.zhou, 'g6')
        self.service.im.send = lambda *args, **kwargs: {
            'sent': False, 'code': '403', 'reason': 'missing_scope',
        }
        with self.assertRaises(PmError) as denied:
            self.service.confirm(self.zhou, preview['id'], 'mock_send')
        self.assertEqual(denied.exception.status, 403)
        self.assertEqual(self.count("SELECT COUNT(*) FROM receipts WHERE status = 'mock_sent'"), 0)
        note = self.service.project(self.zhou, 'g6')['project']['note']
        self.service.sheet.write_values = lambda *args, **kwargs: {
            'written': False, 'code': '403', 'reason': 'missing_scope',
        }
        with self.assertRaises(PmError) as sheet_denied:
            self.service.writeback(self.zhou, 'g6', 1, {'note': '不应留下'})
        self.assertEqual(sheet_denied.exception.status, 403)
        self.assertEqual(self.service.project(self.zhou, 'g6')['project']['note'], note)

    def test_node_change_shows_up_in_the_latest_answer(self):
        saved = self.service.writeback(self.zhou, 'g6', 1, {
            'node_id': 'g6-sample', 'node_status': 'done', 'due_on': '2026-12-27',
        })
        self.assertEqual(saved['revision'], 2)
        node = next(item for item in self.service.project(self.zhou, 'g6')['nodes'] if item['id'] == 'g6-sample')
        self.assertEqual(node['status'], 'done')
        self.assertEqual(node['due_on'], '2026-12-27')
        self.assertIn('参数未回', self.service.project(self.zhou, 'g6')['project']['note'])
        answer = self.service.ask(self.zhou, Grove_QUESTION)
        blob = json.dumps(answer, ensure_ascii=False)
        self.assertIn('已完成', blob)
        self.assertIn('2026-12-27', blob)
        proof = self.service.evidence(self.zhou, answer['items'][0]['evidence_url'].rsplit('/', 1)[-1])
        self.assertIn('已完成', proof['quote'])
        self.assertIn('2026-12-27', proof['quote'])

    def test_one_plan_failure_does_not_block_another_and_due_point_is_unique(self):
        self.service.set_scope(self.lin, 'authorized')
        self.service.converse(self.lin, '创建跟进 Cedar 配件 每天 09:30')
        self.service.converse(self.zhou, '创建跟进 Grove HE 每天 09:30')
        with self.service.store.lock:
            self.service.store.conn.execute(
                '''INSERT INTO plans VALUES (?, ?, ?, 'active', ?, ?, ?, ?, 0, NULL, ?, NULL, ?, 1, ?)''',
                ('plan_bad', 'missing', 'lin', 'Asia/Shanghai', 'daily', '09:30', None,
                 '["不用跟了"]', '2026-12-21T09:30:00+08:00', DEMO_NOW.isoformat()),
            )
            self.service.store.conn.commit()
        self.clock['at'] = DEMO_NOW.replace(minute=30)
        self.assertTrue(self.wait_until(lambda: self.count(
            "SELECT COUNT(*) FROM previews WHERE project_id = 'g6' AND plan_id IS NOT NULL"
        ) >= 1))
        self.assertGreaterEqual(self.count(
            "SELECT COUNT(*) FROM previews WHERE project_id = 'part' AND plan_id IS NOT NULL"
        ), 1)
        self.clock['at'] = DEMO_NOW.replace(minute=38)
        g6_ids = self._preview_ids('g6')
        part_ids = self._preview_ids('part')
        path = self.service.store.path
        self.service.close()
        again = Service(path, now=lambda: self.clock['at'])
        try:
            time.sleep(0.45)
            self.assertEqual(self._preview_ids('g6', again), g6_ids)
            self.assertEqual(self._preview_ids('part', again), part_ids)
            self.assertEqual(len(g6_ids), 1)
            self.assertEqual(len(part_ids), 1)
        finally:
            again.close()
            self.service = Service(path, now=lambda: self.clock['at'])

    def _preview_ids(self, project_id, service=None):
        service = service or self.service
        with service.store.lock:
            rows = service.store.conn.execute(
                'SELECT id FROM previews WHERE project_id = ? AND plan_id IS NOT NULL ORDER BY id',
                (project_id,),
            ).fetchall()
        return [row['id'] for row in rows]

    def test_wall_clock_service_fires_without_tick(self):
        directory, service = fresh(wall_now)
        try:
            delta = abs((service.now() - wall_now()).total_seconds())
            self.assertLess(delta, 5)
            token = service.login('lin')['token']
            service.converse(token, '创建跟进 Cedar 87 每天 09:30')
            past = (wall_now() - timedelta(minutes=1)).isoformat()
            with service.store.lock:
                service.store.conn.execute(
                    "UPDATE plans SET next_run_at = ? WHERE project_id = 'c87'", (past,),
                )
                service.store.conn.commit()
            def preview_count():
                with service.store.lock:
                    return service.store.conn.execute(
                        "SELECT COUNT(*) FROM previews WHERE project_id = 'c87'"
                    ).fetchone()[0]
            self.assertTrue(self.wait_until(lambda: preview_count() >= 1))
            self.assertEqual(service.im.network_calls, 0)
        finally:
            service.close()
            directory.cleanup()


class WallClockServer(unittest.TestCase):
    def test_serve_uses_process_clock(self):
        directory = tempfile.TemporaryDirectory()
        server = serve(Path(directory.name) / 'pm.sqlite3', 0)
        try:
            delta = abs((server.service.now() - wall_now()).total_seconds())
            self.assertLess(delta, 5)
        finally:
            server.service.close()
            server.server_close()
            directory.cleanup()


if __name__ == '__main__':
    unittest.main()
