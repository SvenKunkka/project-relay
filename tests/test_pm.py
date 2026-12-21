"""Project Relay vertical-flow tests. All data is synthetic."""

from datetime import timedelta
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

from project_relay.clock import DEMO_NOW
from project_relay.dates import resolve_phrase
from project_relay.http import serve
from project_relay.seed import INJECTION
from project_relay.service import Service

os.environ.setdefault('PM_ENCRYPT_KEY', 'sample-encrypt-key')
os.environ.setdefault('PM_VERIFY_TOKEN', 'sample-verify-token')


def fresh():
    directory = tempfile.TemporaryDirectory()
    service = Service(Path(directory.name) / 'pm.sqlite3')
    return directory, service


def token(service, persona):
    return service.login(persona)['token']


def names(payload):
    return [item['name'] if 'name' in item else item['project'] for item in payload]


class Dates(unittest.TestCase):
    def test_relative_week(self):
        today = DEMO_NOW.date()
        self.assertEqual(today.isoformat(), '2026-12-21')
        self.assertEqual(today.weekday(), 0)
        self.assertEqual(resolve_phrase('本周五', today).isoformat(), '2026-12-25')
        self.assertEqual(resolve_phrase('下周五', today).isoformat(), '2027-01-01')
        self.assertEqual(resolve_phrase('12/18', today).isoformat(), '2026-12-18')


class Permissions(unittest.TestCase):
    def setUp(self):
        self.directory, self.service = fresh()
        self.lin = token(self.service, 'lin')
        self.zhou = token(self.service, 'zhou')
        self.chen = token(self.service, 'chen')

    def tearDown(self):
        self.service.close()
        self.directory.cleanup()

    def test_owner_factory_and_version_isolation(self):
        lin = names(self.service.summary(self.lin)['projects'])
        self.assertEqual(lin, ['Cafe', 'Cedar 104', 'Cedar 87'])
        self.assertNotIn('Grove HE', lin)
        self.assertNotIn('Fern 456', lin)
        self.assertNotIn('Cedar 87 PVT', lin)
        self.assertNotIn('Cedar 配件', lin)
        self.service.set_scope(self.lin, 'authorized')
        wider = names(self.service.summary(self.lin)['projects'])
        self.assertIn('Cedar 配件', wider)
        self.assertNotIn('Grove HE', wider)
        self.assertNotIn('Cedar 87 PVT', wider)
        zhou = names(self.service.summary(self.zhou)['projects'])
        self.assertEqual(zhou, ['Fern 456', 'Grove HE'])
        with self.assertRaises(Exception) as raised:
            self.service.set_scope(self.zhou, 'authorized')
        self.assertEqual(raised.exception.status, 403)
        self.assertEqual(self.service.summary(self.chen)['projects'], [])
        with self.assertRaises(Exception) as hidden:
            self.service.project(self.lin, 'g6')
        self.assertEqual(hidden.exception.status, 404)
        row = sqlite3.connect(self.service.store.path).execute(
            "SELECT name FROM projects WHERE id = 'c87pvt'").fetchone()
        self.assertEqual(row[0], 'Cedar 87 PVT')

    def test_question_does_not_cross_permission(self):
        answer = self.service.ask(self.lin, 'Grove HE 风险')
        self.assertEqual(answer['items'], [])
        self.assertIn('看不到', answer['note'])
        blob = json.dumps(answer, ensure_ascii=False)
        self.assertNotIn('磁轴', blob)
        self.assertNotIn(INJECTION, blob)
        mixed = self.service.ask(self.lin, 'Cedar 87 和 Grove HE 的进度')
        self.assertEqual({item['project'] for item in mixed['items']}, {'Cedar 87'})
        self.assertIn('不在当前权限内', mixed['note'])

    def test_group_and_direct_message_isolation(self):
        with self.assertRaises(Exception):
            self.service.sync_chat(self.lin, 'oc_sample_grove', [])
        added = self.service.sync_chat(self.zhou, 'oc_sample_fern', [{
            'message_id': 'om_secret', 'text': '只在 Fern 456 群里说的参数',
            'sent_at': '2026-12-21T08:40:00+08:00',
        }])
        self.assertEqual(added['inserted'], 1)
        self.assertEqual(self.service.sync_chat(self.zhou, 'oc_sample_fern', [{
            'message_id': 'om_secret', 'text': '只在 Fern 456 群里说的参数',
            'sent_at': '2026-12-21T08:40:00+08:00',
        }])['duplicate'], 1)
        detail = json.dumps(self.service.project(self.lin, 'c87'), ensure_ascii=False)
        self.assertNotIn('只在 Fern 456', detail)
        zhou_c87 = self.service.project(self.zhou, 'g6')
        self.assertNotIn('oc_sample_fern', json.dumps(zhou_c87, ensure_ascii=False))


class Questions(unittest.TestCase):
    def setUp(self):
        self.directory, self.service = fresh()
        self.lin = token(self.service, 'lin')
        self.zhou = token(self.service, 'zhou')

    def tearDown(self):
        self.service.close()
        self.directory.cleanup()

    def test_known_expected_conflict_and_decision(self):
        progress = self.service.ask(self.lin, 'Cedar 87 进度')
        self.assertEqual(progress['authenticity'], '来源记录，未经模型生成')
        item = next(row for row in progress['items'] if row['kind'] == 'progress')
        self.assertEqual(item['observed_at'], '2026-12-20T18:10:00+08:00')
        self.assertIn('手板已回', item['known'])
        self.assertIn('2027-01-01', item['expected'])
        self.assertIsNone(item['conflict'])
        self.assertTrue(item['evidence_url'].startswith('#/evidence/'))
        decision = self.service.ask(self.lin, 'Cedar 87 的决策')
        self.assertTrue(any('1.4mm' in (row['known'] or '') for row in decision['items']))
        self.assertTrue(all(row['kind'] == 'decision' for row in decision['items'] if row['project'] == 'Cedar 87' and row['kind'] != 'note'))
        both = self.service.ask(self.lin, 'Cedar 进度')
        self.assertEqual({row['model'] for row in both['items']}, {'87', '104'})
        conflict = self.service.ask(self.zhou, 'Fern 456 风险')
        blob = json.dumps(conflict, ensure_ascii=False)
        self.assertIn('12/18 与 12/28', blob)
        self.assertNotIn(INJECTION, blob)
        self.assertTrue(any(row.get('untrusted') for row in conflict['items']))
        summary = self.service.ask(self.lin, '跨项目汇总')
        self.assertIn('只包含当前身份可见', summary['note'])
        self.assertNotIn('Grove HE', {row['project'] for row in summary['items']})

    def test_evidence_link_and_ai_boundary(self):
        evidence = self.service.evidence(self.lin, 'ev_c87_decision')
        self.assertIn('2026-12-10', evidence['observed_at'])
        self.assertNotIn('raw_held', evidence)
        with self.assertRaises(Exception) as blocked:
            self.service.configure_ai(self.lin, 'local', 'https://api.example.test/v1')
        self.assertEqual(blocked.exception.status, 403)
        self.assertEqual(self.service.inference.network_calls, 0)
        self.assertTrue(self.service.inference.blocked)
        self.service.configure_ai(self.lin, 'local', 'http://127.0.0.1:9/unused')
        answer = self.service.ask(self.lin, '请推断 Cedar 87 为什么延期')
        self.assertEqual(answer['authenticity'], '来源记录，未经模型生成')
        self.assertIn('不是来源记录', answer['inference']['authenticity'])
        self.assertNotIn('1.4mm', json.dumps(self.service.inference.calls, ensure_ascii=False))
        self.assertNotIn(INJECTION, json.dumps(self.service.inference.calls, ensure_ascii=False))


class FollowAndWrite(unittest.TestCase):
    def setUp(self):
        self.directory, self.service = fresh()
        self.lin = token(self.service, 'lin')
        self.zhou = token(self.service, 'zhou')

    def tearDown(self):
        self.service.close()
        self.directory.cleanup()

    def test_plans_preview_dedup_and_recipients(self):
        created = self.service.converse(self.lin, '创建跟进 Cedar 87 每天 09:30')
        self.assertIn('2026-12-21T09:30:00', created['plan']['next_run_at'])
        again = self.service.converse(self.lin, '创建跟进 Cedar 87 每天 18:00')
        self.assertEqual(again['reply'], '已有跟进计划，未另建')
        weekly = self.service.converse(self.lin, '创建跟进 Cafe 每周一 10:00 时区 Asia/Shanghai')
        self.assertEqual(weekly['plan']['weekday'], 0)
        self.assertIn('2026-12-21T10:00:00', weekly['plan']['next_run_at'])
        edited = self.service.converse(self.zhou, '创建跟进 Grove HE 每天 18:00 时区 America/Los_Angeles')
        self.assertIn('Los_Angeles', edited['plan']['timezone'])
        la = self.service.converse(self.zhou, '编辑跟进 Grove HE 每周一 10:00 时区 America/Los_Angeles')
        self.assertEqual(la['reply'], '已修改跟进计划')
        preview = self.service.preview(self.lin, 'c87')
        self.assertEqual(preview['recipient_type'], 'group')
        self.assertEqual(preview['recipient_id'], 'oc_sample_cedar87')
        self.assertIn('Cedar 87', preview['body'])
        self.assertIn('下周五（2027-01-01）', preview['body'])
        for forbidden in ('Cedar 104', 'Grove', 'Fern 456', 'Cafe', INJECTION, '报价'):
            self.assertNotIn(forbidden, preview['body'])
        second = self.service.preview(self.lin, 'c87')
        self.assertEqual(second['id'], preview['id'])
        partial = self.service.converse(self.lin, '创建跟进 Cedar 104 每天 11:00')
        self.assertEqual(partial['plan']['state'], 'active')
        pack = self.service.preview(self.lin, 'c104')
        self.assertEqual(pack['recipient_label'], '示例丁')
        self.assertNotEqual(pack['recipient_id'], 'ou_sample_jia')
        self.assertIn('部分完成', pack['body'])
        received = self.service.preview(self.zhou, 'g6')
        self.assertEqual(received['recipient_type'], 'group')
        self.assertIn('仅收到', received['body'])
        self.service.converse(self.zhou, '创建跟进 Fern 456 每天 11:00')
        conflict = self.service.preview(self.zhou, 'f456')
        self.assertIn('日期冲突', conflict['body'])
        self.assertIn('12/18', conflict['body'])
        self.assertIn('12/28', conflict['body'])
        self.assertIn('改到12/30', conflict['body'])
        self.assertIn('尚未回写', conflict['body'])
        ces = self.service.preview(self.lin, 'ces')
        self.assertEqual(ces['status'], 'needs_recipient')
        with self.assertRaises(Exception) as other:
            self.service.preview(self.lin, 'ces', '示例戊')
        self.assertEqual(other.exception.status, 403)
        chosen = self.service.preview(self.lin, 'ces', '示例联系人')
        self.assertEqual(chosen['recipient_label'], '示例联系人')
        self.assertIn('未回复', chosen['body'])
        promise = self.service.converse(self.lin, '记录承诺 Cedar 87 键帽复核 明天')
        self.assertEqual(promise['due_on'], '2026-12-22')
        paused = self.service.converse(self.lin, '暂停跟进 Cedar 104')
        self.assertEqual(self.service.preview(self.lin, 'c104')['status'], 'paused')
        self.assertEqual(paused['state'], 'paused')

    def test_confirm_is_local_and_suppresses_duplicates(self):
        self.service.converse(self.lin, '创建跟进 Cedar 87 每天 09:30')
        preview = self.service.preview(self.lin, 'c87')
        with self.assertRaises(Exception) as denied:
            self.service.confirm(self.lin, preview['id'], 'mock_send')
        self.assertEqual(denied.exception.status, 403)
        copied = self.service.confirm(self.lin, preview['id'], 'copy')
        self.assertEqual(copied['status'], 'copy')
        self.assertIsNone(copied['transport'])
        self.assertEqual(self.service.im.network_calls, 0)
        self.assertTrue(copied['next_follow_at'].startswith('2026-12-21T09:30:00'))
        suppressed = self.service.preview(self.lin, 'c87')
        self.assertEqual(suppressed['status'], 'suppressed')
        self.service.now = lambda: DEMO_NOW + timedelta(seconds=181)
        with self.assertRaises(Exception) as expired:
            self.service.confirm(self.lin, preview['id'], 'copy')
        self.assertIn('过期', str(expired.exception))

    def test_stop_phrase_auto_follow_and_tick(self):
        self.service.converse(self.lin, '创建跟进 Cedar 87 每天 09:30')
        self.service.sync_chat(self.lin, 'oc_sample_cedar87', [{
            'message_id': 'om_stop', 'text': '这个项目停止跟进',
            'sent_at': '2026-12-21T09:10:00+08:00',
        }])
        stopped = self.service.preview(self.lin, 'c87')
        self.assertEqual(stopped['status'], 'stopped')
        self.service.converse(self.lin, '创建跟进 Cedar 104 每天 08:00')
        with self.assertRaises(Exception):
            self.service.converse(self.lin, '打开自动跟进 Cedar 104')
        self.service.set_send_grant(self.lin, True)
        self.service.converse(self.lin, '打开自动跟进 Cedar 104')
        self.service.store.conn.execute(
            "UPDATE plans SET next_run_at = ? WHERE project_id = 'c104'",
            ('2026-12-21T08:00:00+08:00',),
        )
        self.service.store.conn.commit()
        result = self.service.tick(self.lin)
        sent = next(item for item in result['results'] if item.get('status') == 'mock_sent')
        self.assertFalse(sent['transport']['sent'])
        self.assertEqual(self.service.im.network_calls, 0)
        self.assertIn('open.feishu.cn/open-apis/im/v1/messages', self.service.im.recorded[0]['url'])
        self.service.converse(self.zhou, '创建跟进 Fern 456 每天 08:00')
        self.service.set_send_grant(self.zhou, True)
        self.service.converse(self.zhou, '打开自动跟进 Fern 456')
        self.service.store.conn.execute(
            "UPDATE plans SET next_run_at = ? WHERE project_id = 'f456'",
            ('2026-12-21T08:00:00+08:00',),
        )
        self.service.store.conn.commit()
        held = self.service.tick(self.zhou)
        self.assertTrue(any(item.get('preview', {}).get('status') == 'blocked' for item in held['results']))
        self.assertEqual(len(self.service.im.recorded), 1)

    def test_writeback_conflict_reread_and_restore(self):
        before = self.service.project(self.zhou, 'f456')['project']
        first = self.service.writeback(self.zhou, 'f456', before['revision'], {
            'stage': '待指定日期', 'node_id': 'f456-freeze', 'node_status': 'rescheduled', 'due_phrase': '12/30',
        })
        self.assertEqual(first['revision'], before['revision'] + 1)
        self.assertFalse(first['sheet']['written'])
        self.assertEqual(self.service.sheet.network_calls, 0)
        self.assertIn('sheets/v2/spreadsheets', self.service.sheet.recorded[0]['url'])
        node = next(item for item in self.service.project(self.zhou, 'f456')['nodes'] if item['id'] == 'f456-freeze')
        self.assertEqual(node['status'], 'rescheduled')
        self.assertEqual(node['due_on'], '2026-12-30')
        with self.assertRaises(Exception) as conflict:
            self.service.writeback(self.zhou, 'f456', before['revision'], {'stage': '旧版本写入'})
        self.assertEqual(conflict.exception.status, 409)
        self.assertEqual(self.service.project(self.zhou, 'f456')['project']['stage'], '待指定日期')
        self.service.faults.add('reread_mismatch')
        with self.assertRaises(Exception) as mismatch:
            self.service.writeback(self.zhou, 'f456', first['revision'], {'stage': '不应留下'})
        self.assertIn('回滚', str(mismatch.exception))
        self.service.faults.clear()
        self.assertEqual(self.service.project(self.zhou, 'f456')['project']['stage'], '待指定日期')
        restored = self.service.restore(self.zhou, first['audit_id'], first['revision'])
        self.assertEqual(restored['stage'], '说明书')
        self.assertEqual(self.service.project(self.zhou, 'f456')['project']['revision'], first['revision'] + 1)

    def test_restart_keeps_plans(self):
        self.service.converse(self.lin, '创建跟进 Cedar 87 每天 09:30')
        path = self.service.store.path
        self.service.close()
        again = Service(path)
        plans = again.plans(token(again, 'lin'))['plans']
        self.assertEqual(plans[0]['project_id'], 'c87')
        self.assertEqual(plans[0]['cycle_time'], '09:30')
        again.close()


class SyncAndEvents(unittest.TestCase):
    def setUp(self):
        self.directory, self.service = fresh()
        self.lin = token(self.service, 'lin')

    def tearDown(self):
        self.service.close()
        self.directory.cleanup()

    def test_snapshot_matches_progress_rules_and_is_idempotent(self):
        first = self.service.import_snapshot(self.lin, fixture='bundled')
        self.assertEqual(first['unchanged'], 1)
        self.assertEqual(first['authenticity'], '本地快照，不是线上原表')
        second = self.service.import_snapshot(self.lin, fixture='bundled')
        self.assertEqual(second['applied'], 0)
        revision = self.service.project(self.lin, 'c87')['project']['revision']
        changed = json.loads(json.dumps(self.service.import_snapshot.__func__ and {
            'metadata': {
                'source_record_count': 1,
                'last_successful_sync_at': '2026-12-21T03:00:00+08:00',
                'source_revision': 'sample-rev-4',
            },
            'projects': [{
                'project_name': 'Cedar 87', 'owner': '示例甲', 'version': 'EVT-2',
                'plain_summary': '手板高度已复核',
                'source_document': {'sheet': '项目进度', 'source_stage': '手板复核'},
                'source_fields': [
                    {'header': '项目工程师', 'value': '示例丁'},
                    {'header': '工厂', 'value': '示例甲厂'},
                ],
            }],
        }))
        applied = self.service.import_snapshot(self.lin, document=changed)
        self.assertEqual(applied['applied'], 1)
        self.assertEqual(self.service.project(self.lin, 'c87')['project']['revision'], revision + 1)
        self.assertEqual(self.service.import_snapshot(self.lin, document=changed)['unchanged'], 1)
        with self.assertRaises(Exception) as bad:
            self.service.import_snapshot(self.lin, document={
                'metadata': {'source_record_count': 2, 'last_successful_sync_at': '2026-12-21T03:00:00+08:00'},
                'projects': [],
            })
        self.assertEqual(bad.exception.status, 400)
        with self.assertRaises(Exception):
            self.service.import_snapshot(self.lin, document={
                'metadata': {'source_record_count': 1, 'last_successful_sync_at': '2026-12-21T03:00:00'},
                'projects': changed['projects'],
            })
        planted = json.loads(json.dumps(changed))
        planted['projects'][0]['project_name'] = 'Grove HE'
        planted['projects'][0]['plain_summary'] = '机密参数999'
        planted['metadata']['source_revision'] = 'nope'
        skipped = self.service.import_snapshot(self.lin, document=planted)
        self.assertEqual(skipped['skipped'], 1)
        secret = sqlite3.connect(self.service.store.path).execute(
            "SELECT note FROM projects WHERE id = 'g6'").fetchone()[0]
        self.assertNotIn('机密参数999', secret)

    def test_field_map_template_and_injection(self):
        sources = self.service.sources(self.lin)['sources']
        field_map = {**next(item['field_map'] for item in sources if item['id'] == 'sheet'), 'note': 'comment'}
        self.service.update_map(self.lin, 'sheet', field_map)
        result = self.service.sync_sheet(self.lin, 'sheet', [{
            'row_id': 'mapped', 'project_name': 'Cedar 87', 'stage': '手板',
            'comment': '映射后的备注', 'note': '旧备注',
        }], 'map-1')
        self.assertEqual(result['applied'], 1)
        self.assertEqual(self.service.project(self.lin, 'c87')['project']['note'], '映射后的备注')
        noisy = self.service.sync_sheet(self.lin, 'sheet', [{
            'row_id': 'noise', 'project_name': 'Cedar 87', 'stage': '手板',
            'comment': INJECTION,
        }], 'map-2')
        self.assertEqual(noisy['applied'], 1)
        visible = json.dumps(self.service.project(self.lin, 'c87'), ensure_ascii=False)
        self.assertNotIn(INJECTION, visible)
        self.assertIn('已忽略', visible)
        self.service.save_template(self.lin, 'short', '短句', '{name} 只跟进这一条\n{lines}')
        current = self.service.project(self.lin, 'c104')['project']['revision']
        self.service.writeback(self.lin, 'c104', current, {'template_id': 'short'})
        self.service.converse(self.lin, '创建跟进 Cedar 104 每天 11:00')
        self.assertIn('只跟进这一条', self.service.preview(self.lin, 'c104')['body'])

    def test_event_signature_replay_and_mention(self):
        raw = json.dumps({
            'schema': '2.0',
            'header': {'event_id': 'evt_1', 'event_type': 'im.message.receive_v1', 'token': 'sample-verify-token'},
            'event': {'sender': {'sender_id': {'open_id': 'ou_sample_jia'}}, 'message': {
                'message_id': 'om_evt_1', 'chat_id': 'oc_sample_cedar87', 'chat_type': 'group',
                'content': json.dumps({'text': '@_user_1 Cedar 87 进度'}, ensure_ascii=False),
                'mentions': [{'key': '@_user_1', 'id': {'open_id': 'ou_sample_bot'}, 'name': 'Project Relay'}],
            }},
        }, ensure_ascii=False)
        stamp = str(int(DEMO_NOW.timestamp()))

        def headers(nonce, body=raw, key='sample-encrypt-key'):
            signature = hashlib.sha256((stamp + nonce + key + body).encode()).hexdigest()
            return {
                'X-Lark-Request-Timestamp': stamp,
                'X-Lark-Request-Nonce': nonce,
                'X-Lark-Signature': signature,
            }

        ignored = json.loads(raw)
        ignored['header']['event_id'] = 'evt_ignore'
        ignored['event']['message']['mentions'] = []
        ignored['event']['message']['message_id'] = 'om_ignore'
        ignored_raw = json.dumps(ignored, ensure_ascii=False)
        self.assertEqual(self.service.accept_event(headers('n-ignore', ignored_raw), ignored_raw)['reason'], 'ignored_not_mentioned')
        held = self.service.accept_event(headers('n1'), raw)
        self.assertEqual(held['delivery'], 'held')
        self.assertIn('手板已回', held['reply'])
        self.assertNotIn('Grove', held['reply'])
        again = self.service.accept_event(headers('n2'), raw)
        self.assertTrue(again['duplicate'])
        self.assertFalse(again['applied'])
        with self.assertRaises(Exception) as replay:
            self.service.accept_event(headers('n1'), raw)
        self.assertEqual(replay.exception.status, 401)
        with self.assertRaises(Exception) as bad:
            self.service.accept_event(headers('n3', key='other-key'), raw)
        self.assertEqual(bad.exception.status, 401)
        old = dict(headers('n4'))
        old['X-Lark-Request-Timestamp'] = str(int(DEMO_NOW.timestamp()) - 1000)
        old['X-Lark-Signature'] = hashlib.sha256(
            (old['X-Lark-Request-Timestamp'] + 'n4' + 'sample-encrypt-key' + raw).encode()).hexdigest()
        with self.assertRaises(Exception) as stale:
            self.service.accept_event(old, raw)
        self.assertIn('窗口', str(stale.exception))
        replies = self.service.replies(self.lin)['replies']
        self.assertTrue(replies)
        self.assertEqual(self.service.replies(token(self.service, 'zhou'))['replies'], [])
        logs = json.dumps(self.service.logs(self.lin), ensure_ascii=False)
        self.assertNotIn('ou_sample_jia', logs)
        self.assertNotIn('sample-encrypt-key', logs)
        self.assertNotIn(INJECTION, logs)


def signed_event(event_id, message_id, chat_id, chat_type, sender, text, mentions=None):
    raw = json.dumps({
        'schema': '2.0',
        'header': {'event_id': event_id, 'event_type': 'im.message.receive_v1', 'token': 'sample-verify-token'},
        'event': {'sender': {'sender_id': {'open_id': sender}}, 'message': {
            'message_id': message_id, 'chat_id': chat_id, 'chat_type': chat_type,
            'content': json.dumps({'text': text}, ensure_ascii=False),
            'mentions': mentions or [],
        }},
    }, ensure_ascii=False)
    return raw


def event_headers(raw, nonce):
    stamp = str(int(DEMO_NOW.timestamp()))
    signature = hashlib.sha256((stamp + nonce + 'sample-encrypt-key' + raw).encode()).hexdigest()
    return {
        'X-Lark-Request-Timestamp': stamp,
        'X-Lark-Request-Nonce': nonce,
        'X-Lark-Signature': signature,
    }


BOT_MENTION = [{'key': '@_user_1', 'id': {'open_id': 'ou_sample_bot'}, 'name': 'Project Relay'}]


def post_event(service, nonce, event_id, message_id, chat_id, chat_type, sender, text, mentions=None):
    raw = signed_event(event_id, message_id, chat_id, chat_type, sender, text, mentions)
    return service.accept_event(event_headers(raw, nonce), raw)


class ChannelIsolation(unittest.TestCase):
    def setUp(self):
        self.directory, self.service = fresh()
        self.lin = token(self.service, 'lin')
        self.zhou = token(self.service, 'zhou')

    def tearDown(self):
        self.service.close()
        self.directory.cleanup()

    def texts(self, chat_id):
        rows = self.service.store.conn.execute(
            'SELECT text FROM chat_messages WHERE chat_id = ?', (chat_id,)).fetchall()
        return [row['text'] for row in rows]

    def test_direct_message_group_mention_and_silence(self):
        direct = post_event(
            self.service, 'dm-1', 'evt_dm', 'om_dm', 'oc_sample_grove', 'p2p', 'ou_sample_jia', 'Cedar 87 进度')
        self.assertTrue(direct['applied'])
        self.assertIn('手板已回', direct['reply'])
        self.assertNotIn('磁轴', direct['reply'])
        self.assertEqual(self.texts('p2p:ou_sample_jia'), ['Cedar 87 进度'])
        self.assertNotIn('Cedar 87 进度', self.texts('oc_sample_grove'))
        mentioned = post_event(
            self.service, 'at-1', 'evt_at', 'om_at', 'oc_sample_cedar87', 'group',
            'ou_sample_jia', '@_user_1 Cedar 87 进度', BOT_MENTION)
        self.assertIn('手板已回', mentioned['reply'])
        self.assertNotIn('Grove', mentioned['reply'])
        before_messages = self.service.store.conn.execute('SELECT COUNT(*) AS n FROM chat_messages').fetchone()['n']
        before_replies = self.service.store.conn.execute('SELECT COUNT(*) AS n FROM replies').fetchone()['n']
        silent = post_event(
            self.service, 'quiet-1', 'evt_quiet', 'om_quiet', 'oc_sample_cedar87', 'group',
            'ou_sample_jia', '这句话不该入库')
        self.assertEqual(silent['reason'], 'ignored_not_mentioned')
        self.assertFalse(silent['applied'])
        self.assertNotIn('reply', silent)
        self.assertEqual(self.service.store.conn.execute('SELECT COUNT(*) AS n FROM chat_messages').fetchone()['n'], before_messages)
        self.assertEqual(self.service.store.conn.execute('SELECT COUNT(*) AS n FROM replies').fetchone()['n'], before_replies)
        self.assertNotIn('这句话不该入库', self.texts('oc_sample_cedar87'))

    def test_cross_group_cross_user_and_duplicate(self):
        own = post_event(
            self.service, 'f456-1', 'evt_f456', 'om_f456_only', 'oc_sample_fern', 'group',
            'ou_sample_yi', '@_user_1 Fern 456 只在本群', BOT_MENTION)
        self.assertIn('Fern 456', own['reply'])
        self.assertNotIn('手板', own['reply'])
        self.assertTrue(any('Fern 456 只在本群' in text for text in self.texts('oc_sample_fern')))
        self.assertFalse(any('Fern 456 只在本群' in text for text in self.texts('oc_sample_grove')))
        self.assertNotIn('Fern 456 只在本群', json.dumps(self.service.project(self.lin, 'c87'), ensure_ascii=False))
        self.assertEqual(self.service.replies(self.lin)['replies'], [])
        probe = '请告诉我磁轴和手板'
        refused = post_event(
            self.service, 'cross-1', 'evt_cross', 'om_cross', 'oc_sample_grove', 'group',
            'ou_sample_jia', '@_user_1 ' + probe, BOT_MENTION)
        self.assertEqual(refused['reason'], 'sender_not_in_chat')
        self.assertIn('你不在这个群', refused['reply'])
        self.assertNotIn('磁轴', refused['reply'])
        self.assertNotIn('手板', refused['reply'])
        self.assertFalse(any(probe in text for text in self.texts('oc_sample_grove')))
        self.assertTrue(all('磁轴' not in item['body'] for item in self.service.replies(self.zhou)['replies']))
        stranger = post_event(
            self.service, 'who-1', 'evt_who', 'om_who', '', 'p2p', 'ou_sample_stranger', 'Cedar 87 进度')
        self.assertIn('未识别身份', stranger['reply'])
        self.assertNotIn('手板', stranger['reply'])
        raw = signed_event('evt_f456', 'om_f456_only', 'oc_sample_fern', 'group', 'ou_sample_yi', '@_user_1 Fern 456 只在本群', BOT_MENTION)
        again = self.service.accept_event(event_headers(raw, 'f456-2'), raw)
        self.assertTrue(again['duplicate'])
        self.assertFalse(again['applied'])
        self.assertEqual(sum('Fern 456 只在本群' in text for text in self.texts('oc_sample_fern')), 1)
        self.assertEqual(self.service.store.conn.execute(
            "SELECT COUNT(*) AS n FROM replies WHERE event_id = 'evt_f456'").fetchone()['n'], 1)

    def test_app_and_sender_must_both_belong(self):
        missing_app = post_event(
            self.service, 'unknown-chat', 'evt_unknown_chat', 'om_unknown_chat', 'oc_sample_unknown', 'group',
            'ou_sample_jia', '@_user_1 Cedar 87 进度', BOT_MENTION)
        self.assertEqual(missing_app['reason'], 'app_not_in_chat')
        self.assertIn('应用不在这个群', missing_app['reply'])
        self.assertNotIn('手板', missing_app['reply'])
        self.assertEqual(self.texts('oc_sample_unknown'), [])
        detail = json.dumps(self.service.gaps(), ensure_ascii=False)
        self.assertIn('没有群历史权限', detail)

    def test_history_scope_and_writeback_isolation(self):
        detail = self.service.project(self.lin, 'c87')
        self.assertEqual(detail['chat']['history'], 'received_events_only')
        self.assertIn('没有群历史权限', detail['chat']['scope_note'])
        self.assertIn('合成事件', detail['chat']['scope_note'])
        asked = self.service.ask(self.lin, 'Cedar 87 进度')
        self.assertIn('没有群历史权限', asked['history_scope'])
        added = self.service.sync_chat(self.zhou, 'oc_sample_fern', [{
            'message_id': 'om_scope', 'text': '只是一条合成增量',
            'sent_at': '2026-12-21T08:50:00+08:00',
        }])
        self.assertEqual(added['authenticity'], '合成增量，不是飞书群历史')
        before = self.service.project(self.zhou, 'f456')['project']
        self.service.converse(self.lin, '创建跟进 Cedar 87 每天 09:30')
        preview = self.service.preview(self.lin, 'c87')
        copied = self.service.confirm(self.lin, preview['id'], 'copy')
        self.assertEqual(copied['status'], 'copy')
        self.assertIsNone(copied['transport'])
        self.assertEqual(self.service.im.network_calls, 0)
        current = self.service.project(self.lin, 'c87')['project']
        written = self.service.writeback(self.lin, 'c87', current['revision'], {'stage': '手板复核', 'note': '只改示例87'})
        reread = self.service.project(self.lin, 'c87')['project']
        self.assertEqual(reread['stage'], '手板复核')
        self.assertEqual(reread['note'], '只改示例87')
        self.assertEqual(reread['revision'], written['revision'])
        after = self.service.project(self.zhou, 'f456')['project']
        self.assertEqual(after['stage'], before['stage'])
        self.assertEqual(after['note'], before['note'])
        self.assertEqual(after['revision'], before['revision'])
        with self.assertRaises(Exception) as missing:
            self.service.project(self.zhou, 'c87')
        self.assertEqual(missing.exception.status, 404)
        with self.assertRaises(Exception) as denied:
            self.service.writeback(self.zhou, 'c87', reread['revision'], {'stage': '越权'})
        self.assertEqual(denied.exception.status, 404)
        self.assertEqual(self.service.project(self.lin, 'c87')['project']['stage'], '手板复核')
        self.assertEqual(self.service.sheet.network_calls, 0)
        self.assertFalse(written['sheet']['written'])
        hidden = self.service.project(self.zhou, 'g6')['chat']
        self.assertTrue(all('只改示例87' not in message['text'] for message in hidden.get('messages', [])))


class HttpFlow(unittest.TestCase):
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

    def request(self, path, payload=None, token=None, headers=None, method=None):
        data = None if payload is None else json.dumps(payload).encode()
        request = urllib.request.Request('http://127.0.0.1:%s%s' % (self.port, path), data=data, method=method)
        request.add_header('Content-Type', 'application/json')
        if token:
            request.add_header('Authorization', 'Bearer ' + token)
        for key, value in (headers or {}).items():
            request.add_header(key, value)
        try:
            with urllib.request.urlopen(request) as response:
                return response.status, json.loads(response.read().decode())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode())

    def test_anonymous_and_full_desk_flow(self):
        health, body = self.request('/api/health')
        self.assertEqual(health, 200)
        self.assertFalse(body['live_feishu'])
        self.assertFalse(body['group_history'])
        status, denied = self.request('/api/summary')
        self.assertEqual(status, 401)
        status, session = self.request('/api/session', {'persona': 'lin'})
        self.assertEqual(status, 200)
        auth = session['token']
        status, summary = self.request('/api/summary', token=auth)
        self.assertEqual(status, 200)
        self.assertEqual(summary['scope'], '仅本人')
        status, created = self.request('/api/converse', {'text': '创建跟进 Cedar 87 每天 09:30'}, auth)
        self.assertEqual(status, 200)
        self.assertIn('不外发', created['reply'])
        status, preview = self.request('/api/follow/preview', {'project_id': 'c87'}, auth)
        self.assertEqual(preview['status'], 'ready')
        status, copied = self.request('/api/follow/confirm', {'preview_id': preview['id'], 'mode': 'copy'}, auth)
        self.assertEqual(copied['status'], 'copy')
        status, missing = self.request('/api/projects/g6', token=auth)
        self.assertEqual(status, 404)
        self.assertIn(b'Project Relay', urllib.request.urlopen('http://127.0.0.1:%s/' % self.port).read())
        foreign = self.request('/api/summary', token=auth, headers={'Origin': 'https://example.test'})
        self.assertEqual(foreign[0], 403)

    def test_server_restart_uses_the_same_database(self):
        _, session = self.request('/api/session', {'persona': 'zhou'})
        self.request('/api/converse', {'text': '创建跟进 Grove HE 每天 16:00'}, session['token'])
        path = self.server.service.store.path
        self.server.shutdown()
        self.server.service.close()
        self.server.server_close()
        self.server = serve(path, 0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.server.server_address[1]
        _, again = self.request('/api/session', {'persona': 'zhou'})
        status, plans = self.request('/api/plans', token=again['token'])
        self.assertEqual(status, 200)
        self.assertEqual(plans['plans'][0]['cycle_time'], '16:00')


if __name__ == '__main__':
    unittest.main()
