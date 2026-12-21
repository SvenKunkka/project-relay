"""Regression locks for the 25 gaps in the 2026-12-21 independent retest."""

from datetime import timedelta
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time
import unittest

from project_relay.adapters import BOT_OPEN_ID
from project_relay.clock import DEMO_NOW
from project_relay.errors import PmError
from project_relay.service import Service

os.environ.setdefault('PM_ENCRYPT_KEY', 'sample-encrypt-key')
os.environ.setdefault('PM_VERIFY_TOKEN', 'sample-verify-token')

QUESTION = '请用一句话告诉我 Cedar 87 最新进度，并附上证据。'
NOTE = 'BLIND-27 手板高度已复核通过，试产改至12月29日'


def fresh():
    directory = tempfile.TemporaryDirectory()
    service = Service(Path(directory.name) / 'pm.sqlite3')
    return directory, service


def post(service, nonce, text, sender='ou_sample_ding', chat='oc_sample_cedar87', kind='group',
         mention=True, parent=None, event_id=None, message_id=None):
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
            'event_id': event_id or 'evt-' + nonce,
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


class RetestGaps(unittest.TestCase):
    def setUp(self):
        self.directory, self.service = fresh()
        self.lin = self.service.login('lin')['token']
        self.zhou = self.service.login('zhou')['token']
        self.clock = {'minutes': 0}
        self.service.now = lambda: DEMO_NOW + timedelta(minutes=self.clock['minutes'])

    def tearDown(self):
        self.service.close()
        self.directory.cleanup()

    def count(self, sql):
        with self.service.store.lock:
            return self.service.store.conn.execute(sql).fetchone()[0]

    def test_exact_model_latest_and_old_revision(self):
        hidden = self.service.ask(self.lin, 'Cedar 87 PVT 最新进度？')
        self.assertEqual(hidden['items'], [])
        compact = self.service.ask(self.lin, 'Cedar87目前到哪一步了？')
        self.assertEqual([item['project'] for item in compact['items']], ['Cedar 87'])
        direct = post(self.service, 'q4', QUESTION, sender='ou_sample_jia', chat='p2p_lin', kind='p2p')
        self.assertIn('#/evidence/', direct['reply'])
        self.service.sync_sheet(self.lin, 'sheet', [{
            'row_id': 'blind', 'project_name': 'Cedar 87', 'note': '新版-B',
        }], 'rev-2')
        latest = self.service.ask(self.lin, QUESTION)
        self.assertEqual(len(latest['items']), 1)
        self.assertIn('新版-B', latest['items'][0]['quote'])
        self.service.sync_sheet(self.lin, 'sheet', [{
            'row_id': 'blind', 'project_name': 'Cedar 87', 'note': '过期-A',
        }], 'rev-1')
        self.assertEqual(self.service.project(self.lin, 'c87')['project']['note'], '新版-B')

    def test_sheet_row_stays_on_its_project(self):
        self.service.sync_sheet(self.zhou, 'sheet', [{
            'row_id': 'move-31', 'project_name': 'Grove HE', 'note': '周组专属-31',
        }], '1')
        self.service.sync_sheet(self.lin, 'sheet', [{
            'row_id': 'move-31', 'project_name': 'Cedar 87', 'note': '林组专属-42',
        }], '2')
        asked = json.dumps(self.service.ask(self.zhou, 'Grove HE进度'), ensure_ascii=False)
        self.assertNotIn('林组专属-42', asked)
        self.assertIn('周组专属-31', self.service.project(self.zhou, 'g6')['project']['note'])

    def test_group_identity_blocks_other_projects(self):
        cross = post(self.service, 'i3', QUESTION, sender='ou_sample_jia', chat='oc_sample_grove')
        self.assertNotIn('手板', cross['reply'])
        self.assertEqual(cross['reason'], 'sender_not_in_chat')
        mixed = post(self.service, 'i4', 'Fern 456 最新进度', sender='ou_sample_yi', chat='oc_sample_grove')
        self.assertNotIn('说明书', mixed['reply'])
        post(self.service, 'i5', '创建跟进 Cedar 87 每天 09:30', sender='ou_sample_jia', chat='oc_sample_grove')
        self.assertEqual(self.service.plans(self.lin)['plans'], [])

    def test_reply_routing_pending_and_single_hold(self):
        self.service.converse(self.lin, '创建跟进 Cedar 87 每天 09:30')
        preview = self.service.preview(self.lin, 'c87')
        copied = self.service.confirm(self.lin, preview['id'], 'copy')
        self.clock['minutes'] = 1
        post(self.service, 'r2', NOTE, parent=copied['receipt_id'])
        detail = self.service.project(self.lin, 'c87')
        self.assertIn(NOTE, json.dumps(detail['pending'], ensure_ascii=False))
        self.service.converse(self.lin, '创建跟进 Cedar 104 每天 11:00')
        card = self.service.preview(self.lin, 'c104')
        card_copy = self.service.confirm(self.lin, card['id'], 'copy')
        post(self.service, 'r8', 'Cedar 104 内托完工，明天发样', chat='p2p_he', kind='p2p',
             parent=card_copy['receipt_id'])
        self.assertIn('内托完工', json.dumps(self.service.project(self.lin, 'c104'), ensure_ascii=False))
        holds = self.count("SELECT COUNT(*) FROM previews WHERE status = 'needs_confirm'")
        stray_text = '这条私聊没有点名项目'
        stray = post(self.service, 'r4', stray_text, chat='p2p_he', kind='p2p', message_id='m-r4')
        self.assertEqual(self.count("SELECT COUNT(*) FROM previews WHERE status = 'needs_confirm'"), holds)
        self.assertNotIn(stray_text, json.dumps(self.service.project(self.lin, 'c87'), ensure_ascii=False))
        self.assertNotIn(stray_text, json.dumps(self.service.project(self.lin, 'c104'), ensure_ascii=False))
        self.assertNotIn('内托完工', stray['reply'])
        quiet = post(self.service, 'r9', NOTE, mention=False, parent=copied['receipt_id'], message_id='m-r9')
        self.assertIn(NOTE, json.dumps(self.service.project(self.lin, 'c87')['chat'], ensure_ascii=False))
        self.assertNotIn('#/evidence/', quiet['reply'])
        before = self.count('SELECT COUNT(*) FROM replies')
        post(self.service, 'r11a', 'Cedar 87 手板已确认', event_id='evA', message_id='msgA')
        post(self.service, 'r11b', 'Cedar 87 手板已确认', event_id='evB', message_id='msgA')
        self.assertEqual(self.count('SELECT COUNT(*) FROM replies'), before + 1)

    def test_stop_pause_and_new_message_block_old_preview(self):
        self.service.converse(self.lin, '创建跟进 Cedar 87 每天 09:30')
        preview = self.service.preview(self.lin, 'c87')
        self.service.sync_chat(self.lin, 'oc_sample_cedar87', [{
            'message_id': 'keep-going', 'text': '请勿停做，继续推进',
            'sent_at': '2026-12-21T09:01:00+08:00',
        }])
        self.assertNotEqual(self.service.preview(self.lin, 'c87')['status'], 'stopped')
        self.clock['minutes'] = 2
        self.service.sync_chat(self.lin, 'oc_sample_cedar87', [{
            'message_id': 'between', 'text': NOTE, 'sent_at': self.service.now().isoformat(),
        }])
        with self.assertRaises(PmError) as fresh_reply:
            self.service.confirm(self.lin, preview['id'], 'copy')
        self.assertEqual(fresh_reply.exception.status, 409)
        self.service.converse(self.lin, '创建跟进 Cedar 104 每天 11:00')
        other = self.service.preview(self.lin, 'c104')
        self.service.converse(self.lin, '暂停跟进 Cedar 104')
        with self.assertRaises(PmError) as paused:
            self.service.confirm(self.lin, other['id'], 'copy')
        self.assertEqual(paused.exception.status, 409)
        self.service.converse(self.lin, '创建跟进 Cafe 每周一 10:00')
        ces = self.service.preview(self.lin, 'ces', '示例联系人')
        self.service.sync_chat(self.lin, 'oc_sample_cedar87', [{
            'message_id': 'stop-c87', 'text': '不用跟了', 'sent_at': '2026-12-21T09:03:00+08:00',
        }])
        self.assertEqual(self.service.preview(self.lin, 'c87')['status'], 'stopped')
        with self.assertRaises(PmError) as stopped:
            self.service.confirm(self.lin, preview['id'], 'copy')
        self.assertEqual(stopped.exception.status, 409)
        self.assertEqual(ces['status'], 'ready')
        self.assertEqual(ces['recipient_label'], '示例联系人')
        again = self.service.preview(self.lin, 'ces', '示例联系人')
        self.assertEqual(again['id'], ces['id'])
        self.assertEqual(again['status'], 'ready')

    def test_permission_failure_writeback_and_restore(self):
        self.service.converse(self.lin, '创建跟进 Cedar 87 每天 09:30')
        preview = self.service.preview(self.lin, 'c87')
        self.service.confirm(self.lin, preview['id'], 'copy')
        audit_id = self.service.audits(self.lin, 'c87')['audits'][-1]['id']
        with self.assertRaises(PmError) as restore:
            self.service.restore(self.lin, audit_id, 1)
        self.assertEqual(restore.exception.status, 409)
        saved = self.service.writeback(self.lin, 'c87', 1, {
            'note': NOTE, 'stage': '试产准备', 'node_id': 'c87-hand', 'node_status': 'done',
        })
        self.assertFalse(saved['sheet']['written'])
        asked = self.service.ask(self.lin, QUESTION)
        self.assertIn(NOTE, asked['items'][0]['quote'])
        self.assertTrue(asked['items'][0]['evidence_url'].startswith('#/evidence/'))
        self.service.converse(self.lin, '记录承诺 Cedar 87 明细复核 明天')
        commitment = self.service.audits(self.lin, 'c87')['audits'][-1]['id']
        revision = self.service.project(self.lin, 'c87')['project']['revision']
        self.service.restore(self.lin, commitment, revision)
        self.assertNotIn('明细复核', json.dumps(self.service.project(self.lin, 'c87')['nodes'], ensure_ascii=False))
        self.service.sheet.write_values = lambda *args, **kwargs: {
            'written': False, 'reason': 'permission_denied', 'code': 403,
        }
        with self.assertRaises(PmError) as sheet_denied:
            self.service.writeback(self.lin, 'c87', self.service.project(self.lin, 'c87')['project']['revision'], {
                'note': '仅更新本地',
            })
        self.assertIn('permission_denied', str(sheet_denied.exception))
        self.service.set_send_grant(self.lin, True)
        again = self.service.preview(self.lin, 'c87')
        if again['status'] != 'ready':
            self.clock['minutes'] = 20
            again = self.service.preview(self.lin, 'c87')
        self.service.im.send = lambda *args, **kwargs: {
            'sent': False, 'reason': 'permission_denied', 'code': 403,
        }
        with self.assertRaises(PmError) as send_denied:
            self.service.confirm(self.lin, again['id'], 'mock_send')
        self.assertEqual(send_denied.exception.status, 403)
        self.assertEqual(self.count("SELECT COUNT(*) FROM receipts WHERE status = 'mock_sent'"), 0)
        self.assertEqual(self.service.im.network_calls, 0)

    def test_due_clock_revision_and_scheduler(self):
        created = self.service.converse(self.lin, '创建跟进 Cedar 87 每天 21:00 时区 America/New_York')
        self.assertIn('-05:00', created['plan']['next_run_at'])
        self.assertEqual(self.service.tick(self.lin)['results'], [])
        self.service.converse(self.lin, '创建跟进 Cedar 104 每天 09:30')
        self.service.set_send_grant(self.lin, True)
        self.service.converse(self.lin, '打开自动跟进 Cedar 104')
        self.clock['minutes'] = 29
        early = self.service.preview(self.lin, 'c104')
        self.service.writeback(self.lin, 'c104', 1, {'note': '新版本'})
        self.clock['minutes'] = 30
        ticked = self.service.tick(self.lin)
        confirmed = None
        with self.service.store.lock:
            confirmed = self.service.store.conn.execute(
                "SELECT project_revision FROM previews WHERE status = 'confirmed' AND project_id = 'c104'"
            ).fetchone()
        sent = 'mock_sent' in json.dumps(ticked)
        self.assertFalse(sent and confirmed is not None and confirmed['project_revision'] == 1)
        self.assertEqual(early['project_revision'], 1)
        self.clock['minutes'] = 0
        self.service.converse(self.lin, '创建跟进 Cafe 每天 09:30')
        self.clock['minutes'] = 30
        deadline = time.time() + 2
        while time.time() < deadline and self.count(
            "SELECT COUNT(*) FROM previews WHERE project_id = 'ces'"
        ) == 0:
            time.sleep(0.05)
        self.assertGreater(self.count("SELECT COUNT(*) FROM previews WHERE project_id = 'ces'"), 0)
        self.assertEqual(self.count('SELECT COUNT(*) FROM receipts'), 1)
        self.assertEqual(self.service.im.network_calls, 0)
