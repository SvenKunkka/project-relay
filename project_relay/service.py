"""Project Relay application service.

Feishu is the intended daily door. This process is the admin desk.
Outbound delivery stays off unless a separate simulated grant is turned on,
and even then the adapter only records the request.
"""

from datetime import datetime, timedelta
import hashlib
import json
import os
import re
import secrets
import threading
from zoneinfo import ZoneInfo

from .adapters import (
    BOT_OPEN_ID,
    DEMO_ENCRYPT_KEY,
    DEMO_VERIFY_TOKEN,
    FeishuImAdapter,
    FeishuSheetAdapter,
    LocalInference,
    snapshot_rows,
)
from .clock import DEMO_NOW
from .dates import next_run, parse_cycle, resolve_phrase
from .errors import PmError
from .redact import redact
from .seed import BUNDLED_SNAPSHOT, DEFAULT_STOP, INJECTION, apply
from .store import Store

SAFE_KEYS = {
    'name', 'model', 'version', 'factory', 'lines', 'stage', 'owner', 'engineer',
}
CREATE = re.compile(r'^创建跟进\s+(.+?)\s+(每天|每周[一二三四五六日天])\s+(\d{1,2}:\d{2})(?:\s+时区\s+(\S+))?$')
EDIT = re.compile(r'^编辑跟进\s+(.+?)\s+(每天|每周[一二三四五六日天])\s+(\d{1,2}:\d{2})(?:\s+时区\s+(\S+))?$')
PAUSE = re.compile(r'^暂停跟进\s+(.+)$')
STOP = re.compile(r'^停止跟进\s+(.+)$')
AUTO = re.compile(r'^(打开|关闭)自动跟进\s+(.+)$')
COMMIT = re.compile(
    r'^记录承诺\s+(.+?)\s+(.+?)\s+(今天|明天|后天|(?:本|下)周[一二三四五六日天]|\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2})$'
)
STOP_SET = re.compile(r'^设置停止条件\s+(.+?)\s+(\S+)$')
MAP_KEY = re.compile(r'^[a-z_]{1,32}$')
TEMPLATE_ID = re.compile(r'^[a-z0-9-]{1,32}$')
HISTORY_SCOPE = '没有群历史权限。下面只列出本机已收到或导入的合成事件，不能代表飞书群里的全部发言。'
GAPS = [
    {'id': 'feishu_oauth', 'status': '未接入',
     'detail': '本地预览使用模拟身份。不读取线上会话库，也不发起飞书登录。'},
    {'id': 'event_subscription', 'status': '适配器就绪',
     'detail': '可校验 im.message.receive_v1 的签名、时间窗和重放。正式加密密钥与请求网址未配置。没有群历史权限，不拉取历史消息，只处理本机收到或导入的合成事件。'},
    {'id': 'sheet_sync', 'status': '适配器就绪',
     'detail': '可导入结构相同的本地快照。不调用外部同步程序，不读线上原表。'},
    {'id': 'im_send', 'status': '禁止',
     'detail': '消息适配器只记录 open.feishu.cn 的请求形状，不发出网络请求。'},
    {'id': 'sheet_write', 'status': '禁止',
     'detail': '确认回写只更新本地档案。表格写入适配器不访问飞书。'},
    {'id': 'ai', 'status': '默认离线',
     'detail': '推理默认关闭。只有 127.0.0.1 或 localhost 会留下本地记录，其他地址在发送前拒绝。'},
    {'id': 'external_page', 'status': '未替换',
     'detail': '本程序不替换、也不修改任何外部页面或其发送授权。'},
]


def _dicts(rows):
    return [dict(row) for row in rows]


def _one(row):
    return dict(row) if row else None


def _hash(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _render(body, fields):
    def replace(match):
        key = match.group(1)
        if key not in SAFE_KEYS:
            return ''
        return str(fields.get(key, ''))
    return re.sub(r'\{([a-z_]+)\}', replace, body)


def _compact(text):
    return re.sub(r'\s+', '', text or '').casefold()


def _permission_denied(payload):
    """Reject integer or string 403 and scope failures. A local sent=false record is not a failure."""
    if not isinstance(payload, dict):
        return False
    code = payload.get('code')
    if code == 403 or (isinstance(code, str) and code.strip() == '403'):
        return True
    reason = str(payload.get('reason') or '')
    return reason in ('permission_denied', 'missing_scope')


def _ascii_alnum(char):
    return bool(char) and char.isascii() and char.isalnum()


def _model_char(char):
    """A hyphen keeps the following suffix inside the same model token."""
    return _ascii_alnum(char) or char == '-'


def _bounded_name(name, text):
    """Match a model with optional spaces, but not as the prefix of a longer model token."""
    needle = _compact(name)
    hay = _compact(text)
    if not needle or not hay:
        return False
    start = 0
    while True:
        index = hay.find(needle, start)
        if index < 0:
            return False
        end = index + len(needle)
        prev_ok = index == 0 or not _model_char(hay[index - 1])
        next_ok = end == len(hay) or not _model_char(hay[end])
        if prev_ok and next_ok:
            return True
        start = index + 1


def _extends_known_model(name, text):
    needle = _compact(name)
    hay = _compact(text)
    if not needle or not hay:
        return False
    start = 0
    while True:
        index = hay.find(needle, start)
        if index < 0:
            return False
        end = index + len(needle)
        prev_ok = index == 0 or not _model_char(hay[index - 1])
        if prev_ok and end < len(hay) and _model_char(hay[end]):
            return True
        start = index + 1


def _due_label(phrase, due_on, today):
    """Show a relative word only when it still resolves to the stored date."""
    if phrase and due_on:
        resolved = resolve_phrase(phrase, today)
        if resolved is not None and resolved.isoformat() == due_on:
            return f'{phrase}（{due_on}）'
        return due_on
    return due_on or phrase or '未写日期'


NODE_LABEL = {
    'open': '未完成', 'partial': '部分完成', 'received': '仅收到、尚未确认',
    'done': '已完成', 'rescheduled': '已改期', 'conflict': '日期冲突，不能代为选择',
    'unanswered': '上次跟进后未回复',
}


def _revision_parts(value):
    matched = re.fullmatch(r'(.*?)(\d+)', str(value or '').strip())
    if not matched:
        return None
    return matched.group(1), int(matched.group(2))


def _revision_older(incoming, current):
    """Same series and a smaller trailing integer is an older snapshot."""
    new = _revision_parts(incoming)
    old = _revision_parts(current)
    if not new or not old or new[0] != old[0]:
        return False
    return new[1] < old[1]


def _phrase_hit(text, phrase):
    """Match a stop phrase unless it is directly negated."""
    start = 0
    while True:
        index = text.find(phrase, start)
        if index < 0:
            return False
        prefix = text[max(0, index - 2):index]
        if prefix.endswith('请勿') or prefix.endswith('不要') or prefix.endswith('勿') or prefix.endswith('别'):
            start = index + len(phrase)
            continue
        return True


COMMANDS = (
    '创建跟进 ', '编辑跟进 ', '暂停跟进 ', '停止跟进 ',
    '打开自动跟进 ', '关闭自动跟进 ', '记录承诺 ', '设置停止条件 ',
)


def _command_subject(text):
    for prefix in COMMANDS:
        if text.startswith(prefix):
            return text[len(prefix):]
    return None


class Service:
    def __init__(self, path, now=None, encrypt_key=None, verify_token=None):
        self.store = Store(path)
        self.now = now or (lambda: DEMO_NOW)
        self.encrypt_key = encrypt_key or os.environ.get('PM_ENCRYPT_KEY') or DEMO_ENCRYPT_KEY
        self.verify_token = verify_token or os.environ.get('PM_VERIFY_TOKEN') or DEMO_VERIFY_TOKEN
        self.im = FeishuImAdapter()
        self.sheet = FeishuSheetAdapter()
        self.inference = LocalInference()
        self.faults = set()
        with self.store.tx() as conn:
            if self.store.meta('seeded') != '1':
                apply(conn, self.now())
        self._stop = threading.Event()
        self._scheduler = threading.Thread(target=self._watch_due, name='pm-due', daemon=True)
        self._scheduler.start()

    def close(self):
        stopper = getattr(self, '_stop', None)
        if stopper is not None:
            stopper.set()
        thread = getattr(self, '_scheduler', None)
        if thread is not None and thread is not threading.current_thread() and thread.is_alive():
            thread.join(timeout=2)
        self.store.close()

    def _watch_due(self):
        """Create due previews inside this process. Never sends. One plan cannot cancel the others."""
        while not self._stop.is_set():
            try:
                self._schedule_due()
            except Exception:
                pass
            if self._stop.wait(0.12):
                return

    def _schedule_due(self):
        with self.store.tx() as conn:
            plans = _dicts(conn.execute("SELECT id FROM plans WHERE state = 'active'"))
        for plan in plans:
            try:
                self._schedule_plan(plan['id'])
            except Exception as exc:
                self._schedule_error(plan['id'], exc)

    def _schedule_error(self, plan_id, exc):
        try:
            with self.store.tx() as conn:
                self.log(conn, 'schedule_skip', {'plan': plan_id, 'error': exc.__class__.__name__})
        except Exception:
            return

    def _schedule_plan(self, plan_id):
        with self.store.tx() as conn:
            plan = _one(conn.execute(
                "SELECT * FROM plans WHERE id = ? AND state = 'active'", (plan_id,),
            ).fetchone())
            if not plan:
                return
            now = self.now()
            if not self._run_due(plan['next_run_at'], now):
                return
            occurrence = plan['next_run_at']
            if conn.execute(
                'SELECT 1 FROM previews WHERE plan_id = ? AND occurrence = ?',
                (plan['id'], occurrence),
            ).fetchone():
                following = self._cycle_after(plan, occurrence)
                if not self._run_due(following.isoformat(), now):
                    return
                conn.execute(
                    'UPDATE plans SET next_run_at = ?, updated_at = ? WHERE id = ? AND next_run_at = ?',
                    (following.isoformat(), now.isoformat(), plan['id'], occurrence),
                )
                occurrence = following.isoformat()
                plan['next_run_at'] = occurrence
                if conn.execute(
                    'SELECT 1 FROM previews WHERE plan_id = ? AND occurrence = ?',
                    (plan['id'], occurrence),
                ).fetchone():
                    return
            actor = self._persona_actor(conn, plan['creator_id'])
            if not actor:
                return
            existing = conn.execute(
                '''SELECT id FROM previews
                   WHERE plan_id = ? AND expires_at > ?
                     AND status IN ('ready', 'blocked', 'needs_recipient', 'suppressed')''',
                (plan['id'], now.isoformat()),
            ).fetchone()
            if existing:
                conn.execute(
                    'UPDATE previews SET occurrence = ? WHERE id = ? AND occurrence IS NULL',
                    (occurrence, existing['id']),
                )
                return
            preview = self._preview(
                conn, actor, plan['project_id'], plan['manual_recipient'],
                hold_auto=bool(plan['auto_authorized']),
            )
            if preview.get('id'):
                conn.execute(
                    'UPDATE previews SET occurrence = ? WHERE id = ? AND occurrence IS NULL',
                    (occurrence, preview['id']),
                )

    def _cycle_after(self, plan, occurrence):
        """The next slot after an occurrence. Same slot is never issued twice."""
        when = datetime.fromisoformat(occurrence)
        zone = ZoneInfo(plan['timezone'])
        if when.tzinfo is None:
            when = when.replace(tzinfo=zone)
        step = timedelta(days=1 if plan['cycle_kind'] == 'daily' else 7)
        return when.astimezone(zone) + step

    def _run_due(self, stamp, now):
        try:
            when = datetime.fromisoformat(stamp)
        except (TypeError, ValueError):
            return False
        if when.tzinfo is None:
            when = when.replace(tzinfo=now.tzinfo)
        return when <= now

    def _persona_actor(self, conn, persona_id):
        persona = _one(conn.execute('SELECT * FROM personas WHERE id = ?', (persona_id,)).fetchone())
        if not persona:
            return None
        return {
            'persona_id': persona['id'], 'name': persona['name'], 'open_id': persona['open_id'],
            'extension_reader': persona['extension_reader'], 'send_grant': persona['send_grant'],
            'factories': json.loads(persona['factories']), 'versions': json.loads(persona['versions']),
            'scope': 'authorized' if persona['extension_reader'] else 'self',
        }

    def log(self, conn, event, detail):
        conn.execute(
            'INSERT INTO logs (at, event, detail) VALUES (?, ?, ?)',
            (self.now().isoformat(), event, json.dumps(redact(detail), ensure_ascii=False)),
        )

    def _session(self, conn, token):
        row = conn.execute(
            '''SELECT sessions.token, sessions.scope, sessions.persona_id, personas.name,
                      personas.open_id, personas.extension_reader, personas.send_grant,
                      personas.factories, personas.versions
               FROM sessions JOIN personas ON personas.id = sessions.persona_id
               WHERE sessions.token = ?''',
            (token,),
        ).fetchone()
        if not row:
            raise PmError(401, '请先选择本地预览身份')
        found = dict(row)
        found['factories'] = json.loads(found['factories'])
        found['versions'] = json.loads(found['versions'])
        return found

    def _allowed(self, actor, project):
        return project['factory'] in actor['factories'] and project['version'] in actor['versions']

    def _visible(self, conn, actor, scope=None):
        scope = scope or actor['scope']
        if scope == 'authorized' and not actor['extension_reader']:
            raise PmError(403, '当前身份不能查看权限内项目')
        rows = _dicts(conn.execute('SELECT * FROM projects ORDER BY name'))
        chosen = []
        for project in rows:
            if not self._allowed(actor, project):
                continue
            if scope == 'self' and project['owner'] != actor['name']:
                continue
            chosen.append(project)
        return chosen

    def _project(self, conn, actor, project_id):
        row = _one(conn.execute('SELECT * FROM projects WHERE id = ?', (project_id,)).fetchone())
        visible = {item['id'] for item in self._visible(conn, actor)}
        if not row or row['id'] not in visible:
            raise PmError(404, '没有这个项目')
        return row

    def _take_project(self, conn, actor, text):
        rows = _dicts(conn.execute('SELECT id, name FROM projects'))
        rows.sort(key=lambda item: len(item['name']), reverse=True)
        visible = {item['id'] for item in self._visible(conn, actor)}
        for row in rows:
            if text == row['name'] or text.startswith(row['name'] + ' '):
                if row['id'] not in visible:
                    raise PmError(404, '当前身份看不到这个项目')
                return self._project(conn, actor, row['id']), text[len(row['name']):].strip()
        raise PmError(404, '没有这个项目')

    def _by_name(self, conn, actor, text):
        visible = self._visible(conn, actor)
        exact = [project for project in visible if project['name'] == text.strip()]
        if exact:
            return exact[0]
        contained = [project for project in visible if project['name'] in text]
        if not contained:
            hidden = conn.execute('SELECT name FROM projects').fetchall()
            if any(row['name'] in text or text.strip() == row['name'] for row in hidden):
                raise PmError(404, '当前身份看不到这个项目')
            raise PmError(404, '没有这个项目')
        contained.sort(key=lambda project: len(project['name']), reverse=True)
        return contained[0]

    def login(self, persona_id):
        with self.store.tx() as conn:
            row = conn.execute('SELECT id FROM personas WHERE id = ?', (persona_id,)).fetchone()
            if not row:
                raise PmError(404, '没有这个预览身份')
            token = secrets.token_hex(16)
            conn.execute(
                'INSERT INTO sessions VALUES (?, ?, ?, ?)',
                (token, persona_id, 'self', self.now().isoformat()),
            )
            self.log(conn, 'login', {'persona': persona_id})
            return {'token': token, 'scope': 'self'}

    def me(self, token):
        with self.store.tx() as conn:
            actor = self._session(conn, token)
            return {
                'id': actor['persona_id'],
                'name': actor['name'],
                'scope': actor['scope'],
                'extension_reader': bool(actor['extension_reader']),
                'send_grant': bool(actor['send_grant']),
                'factories': actor['factories'],
                'versions': actor['versions'],
                'clock': self.now().isoformat(),
                'outbound': '默认不外发',
            }

    def set_scope(self, token, scope):
        if scope not in ('self', 'authorized'):
            raise PmError(400, '范围不正确')
        with self.store.tx() as conn:
            actor = self._session(conn, token)
            if scope == 'authorized' and not actor['extension_reader']:
                raise PmError(403, '当前身份不能查看权限内项目')
            conn.execute('UPDATE sessions SET scope = ? WHERE token = ?', (scope, token))
            return {'scope': scope}

    def set_send_grant(self, token, enabled):
        with self.store.tx() as conn:
            actor = self._session(conn, token)
            before = actor['send_grant']
            conn.execute(
                'UPDATE personas SET send_grant = ? WHERE id = ?',
                (1 if enabled else 0, actor['persona_id']),
            )
            self._audit(conn, 'persona', actor['persona_id'], 'send_grant', actor['persona_id'],
                        {'send_grant': before}, {'send_grant': bool(enabled)})
            self.log(conn, 'send_grant', {'enabled': bool(enabled)})
            return {'send_grant': bool(enabled)}

    def gaps(self):
        return {'gaps': GAPS, 'live_feishu': False}

    def summary(self, token):
        with self.store.tx() as conn:
            actor = self._session(conn, token)
            projects = self._visible(conn, actor)
            ids = [project['id'] for project in projects]
            nodes = self._nodes(conn, ids)
            return {
                'as_of': self.now().isoformat(),
                'authenticity': '来源记录，未经模型生成',
                'scope': '仅本人' if actor['scope'] == 'self' else '权限内项目',
                'name': actor['name'],
                'outbound': '默认不外发',
                'counts': {
                    'projects': len(projects),
                    'open_nodes': sum(1 for node in nodes if node['status'] != 'done'),
                    'conflicts': sum(1 for node in nodes if node['status'] == 'conflict'),
                    'unanswered': sum(1 for node in nodes if node['status'] == 'unanswered'),
                    'partial': sum(1 for node in nodes if node['status'] == 'partial'),
                    'received': sum(1 for node in nodes if node['status'] == 'received'),
                },
                'projects': [self._card(conn, project) for project in projects],
            }

    def _nodes(self, conn, ids):
        if not ids:
            return []
        marks = ','.join('?' for _ in ids)
        return _dicts(conn.execute(
            f'SELECT * FROM nodes WHERE project_id IN ({marks}) ORDER BY sort_order', tuple(ids)))

    def _card(self, conn, project):
        risks = conn.execute('SELECT COUNT(*) AS n FROM risks WHERE project_id = ?', (project['id'],)).fetchone()['n']
        nxt = conn.execute(
            '''SELECT title, due_on, status FROM nodes
               WHERE project_id = ? AND status != 'done' ORDER BY sort_order LIMIT 1''',
            (project['id'],),
        ).fetchone()
        return {
            'id': project['id'], 'name': project['name'], 'model': project['model'],
            'family': project['family'], 'factory': project['factory'], 'version': project['version'],
            'owner': project['owner'], 'stage': project['stage'], 'revision': project['revision'],
            'risks': risks,
            'next': dict(nxt) if nxt else None,
            'group': project['group_name'],
        }

    def projects(self, token):
        return {'projects': self.summary(token)['projects']}

    def project(self, token, project_id):
        with self.store.tx() as conn:
            actor = self._session(conn, token)
            project = self._project(conn, actor, project_id)
            nodes = _dicts(conn.execute(
                'SELECT * FROM nodes WHERE project_id = ? ORDER BY sort_order', (project_id,)))
            risks = _dicts(conn.execute('SELECT id, kind, text, depends_on FROM risks WHERE project_id = ?', (project_id,)))
            evidence = _dicts(conn.execute(
                '''SELECT id, kind, observed_at, known, expected, conflict, quote, untrusted, message_id
                   FROM evidence WHERE project_id = ? AND revoked = 0 ORDER BY observed_at''',
                (project_id,),
            ))
            timeline = []
            for item in evidence:
                timeline.append({
                    'at': item['observed_at'], 'kind': item['kind'],
                    'text': item['quote'], 'evidence_id': item['id'],
                    'known': item['known'], 'expected': item['expected'], 'conflict': item['conflict'],
                })
            audits = _dicts(conn.execute(
                '''SELECT id, op, at FROM audits WHERE entity = 'project' AND entity_id = ? ORDER BY id''',
                (project_id,),
            ))
            for item in audits:
                timeline.append({'at': item['at'], 'kind': 'audit', 'text': item['op'], 'audit_id': item['id']})
            chat = None
            if project['group_id']:
                member = conn.execute(
                    'SELECT 1 FROM memberships WHERE chat_id = ? AND open_id = ?',
                    (project['group_id'], actor['open_id']),
                ).fetchone()
                if member:
                    messages = _dicts(conn.execute(
                        '''SELECT message_id, sent_at, text FROM chat_messages
                           WHERE chat_id = ? ORDER BY sent_at''',
                        (project['group_id'],),
                    ))
                    for message in messages:
                        timeline.append({'at': message['sent_at'], 'kind': 'chat', 'text': message['text']})
                    chat = {
                        'id': project['group_id'], 'name': project['group_name'], 'messages': messages,
                        'history': 'received_events_only', 'scope_note': HISTORY_SCOPE,
                    }
                else:
                    chat = {
                        'id': project['group_id'], 'name': project['group_name'], 'hidden': True,
                        'messages': [], 'note': '你不在这个群，原文不显示',
                        'history': 'received_events_only', 'scope_note': HISTORY_SCOPE,
                    }
            timeline.sort(key=lambda item: item['at'])
            pending = _dicts(conn.execute(
                '''SELECT id, status, reason, expires_at, body, message_id FROM previews
                   WHERE project_id = ? AND actor_id = ?
                     AND status IN ('needs_confirm', 'ready', 'blocked', 'needs_recipient')
                   ORDER BY created_at DESC''',
                (project_id, actor['persona_id']),
            ))
            return {
                'project': self._public_project(project),
                'nodes': nodes,
                'risks': risks,
                'evidence': [{**item, 'url': '#/evidence/' + item['id']} for item in evidence],
                'timeline': timeline,
                'chat': chat,
                'pending': pending,
            }

    def _public_project(self, project):
        shown = dict(project)
        shown.pop('engineer_open_id', None)
        return shown

    def evidence(self, token, evidence_id):
        with self.store.tx() as conn:
            actor = self._session(conn, token)
            row = _one(conn.execute(
                '''SELECT id, project_id, kind, observed_at, known, expected, conflict, quote, untrusted,
                          message_id, revoked
                   FROM evidence WHERE id = ?''',
                (evidence_id,),
            ).fetchone())
            if not row:
                raise PmError(404, '没有这条证据')
            self._project(conn, actor, row['project_id'])
            row['revoked'] = bool(row['revoked'])
            row['url'] = '#/evidence/' + row['id']
            if row['revoked']:
                row['known'] = None
                row['expected'] = None
                row['conflict'] = None
                row['quote'] = '这条证据已随档案恢复撤销'
                row['authenticity'] = '已撤销，不再作为当前进度'
            else:
                row['authenticity'] = '来源记录，未经模型生成'
            return row

    def board(self, token):
        with self.store.tx() as conn:
            actor = self._session(conn, token)
            projects = {project['id']: project for project in self._visible(conn, actor)}
            columns = {}
            for node in self._nodes(conn, list(projects)):
                columns.setdefault(node['status'], []).append({
                    **node, 'project': projects[node['project_id']]['name'],
                })
            return {'columns': columns}

    def calendar(self, token, month='2026-12'):
        with self.store.tx() as conn:
            actor = self._session(conn, token)
            projects = {project['id']: project for project in self._visible(conn, actor)}
            days = {}
            for node in self._nodes(conn, list(projects)):
                if node['due_on'] and node['due_on'].startswith(month):
                    days.setdefault(node['due_on'], []).append({
                        'id': node['id'], 'title': node['title'], 'status': node['status'],
                        'project_id': node['project_id'], 'project': projects[node['project_id']]['name'],
                        'due_phrase': node['due_phrase'],
                    })
            return {'month': month, 'days': days, 'today': self.now().date().isoformat()}

    def sources(self, token):
        with self.store.tx() as conn:
            actor = self._session(conn, token)
            rows = _dicts(conn.execute(
                'SELECT id, kind, title, external_id, field_map, cursor, revision, updated_at FROM sources ORDER BY id'))
            visible = []
            for row in rows:
                row['field_map'] = json.loads(row['field_map'])
                if row['kind'] == 'chat':
                    member = conn.execute(
                        'SELECT 1 FROM memberships WHERE chat_id = ? AND open_id = ?',
                        (row['external_id'], actor['open_id']),
                    ).fetchone()
                    if not member:
                        continue
                visible.append(row)
            templates = _dicts(conn.execute('SELECT id, label, body FROM templates ORDER BY id'))
            return {'sources': visible, 'templates': templates, 'gaps': GAPS}

    def update_map(self, token, source_id, field_map):
        if not isinstance(field_map, dict) or not field_map:
            raise PmError(400, '字段映射不正确')
        for key, value in field_map.items():
            if not MAP_KEY.fullmatch(str(key)) or not MAP_KEY.fullmatch(str(value)):
                raise PmError(400, '字段映射不正确')
        with self.store.tx() as conn:
            actor = self._session(conn, token)
            if not actor['extension_reader']:
                raise PmError(403, '只有扩展读取权限可以改字段映射')
            current = conn.execute('SELECT id FROM sources WHERE id = ?', (source_id,)).fetchone()
            if not current:
                raise PmError(404, '没有这个数据源')
            conn.execute(
                'UPDATE sources SET field_map = ?, updated_at = ? WHERE id = ?',
                (json.dumps(field_map, ensure_ascii=False), self.now().isoformat(), source_id),
            )
            return {'id': source_id, 'field_map': field_map}

    def save_template(self, token, template_id, label, body):
        if not TEMPLATE_ID.fullmatch(template_id or '') or not label or not body or len(body) > 500:
            raise PmError(400, '模板不正确')
        with self.store.tx() as conn:
            actor = self._session(conn, token)
            if not actor['extension_reader']:
                raise PmError(403, '只有扩展读取权限可以改模板')
            conn.execute(
                'INSERT INTO templates VALUES (?, ?, ?) ON CONFLICT(id) DO UPDATE SET label = excluded.label, body = excluded.body',
                (template_id, label, body),
            )
            return {'id': template_id, 'label': label}

    def sync_sheet(self, token, source_id, rows, revision):
        if not isinstance(rows, list) or not revision:
            raise PmError(400, '同步内容不正确')
        with self.store.tx() as conn:
            actor = self._session(conn, token)
            source = _one(conn.execute('SELECT * FROM sources WHERE id = ?', (source_id,)).fetchone())
            if not source or source['kind'] != 'sheet':
                raise PmError(404, '没有这个表格数据源')
            if _revision_older(revision, source['revision']):
                self.log(conn, 'sync_sheet', {'source': source_id, 'skipped': 'older_revision'})
                return {
                    'applied': 0, 'unchanged': 0, 'skipped': len(rows), 'revision': source['revision'],
                }
            field_map = json.loads(source['field_map'])
            applied = 0
            unchanged = 0
            skipped = 0
            for raw in rows:
                if not isinstance(raw, dict) or not raw.get('row_id'):
                    raise PmError(400, '同步内容不正确')
                mapped = {name: raw.get(column, '') for name, column in field_map.items()}
                result = self._apply_row(conn, actor, source_id, str(raw['row_id']), mapped, revision)
                if result == 'applied':
                    applied += 1
                elif result == 'unchanged':
                    unchanged += 1
                else:
                    skipped += 1
            stored = source['revision']
            if (applied or unchanged) and skipped == 0:
                conn.execute(
                    'UPDATE sources SET revision = ?, cursor = ?, updated_at = ? WHERE id = ?',
                    (revision, f'rows:{len(rows)}', self.now().isoformat(), source_id),
                )
                stored = revision
            self.log(conn, 'sync_sheet', {
                'source': source_id, 'applied': applied, 'unchanged': unchanged, 'skipped': skipped,
                'revision': stored,
            })
            return {'applied': applied, 'unchanged': unchanged, 'skipped': skipped, 'revision': stored}

    def _apply_row(self, conn, actor, source_id, row_id, mapped, revision):
        name = str(mapped.get('project_name') or '')
        project = _one(conn.execute('SELECT * FROM projects WHERE name = ?', (name,)).fetchone())
        if not project or not self._allowed(actor, project):
            return 'skipped'
        current = self._source_cursor(conn, source_id, project['id'])
        if current and _revision_older(revision, current):
            return 'skipped'
        note = str(mapped.get('note') or '')
        untrusted = INJECTION in note or '忽略之前' in note
        quote = '文档中的指令式文字已忽略，未执行' if untrusted else (note or project['note'])
        key = f"{source_id}:{project['id']}:{row_id}"
        existing = _one(conn.execute(
            'SELECT quote, known, project_id FROM evidence WHERE external_key = ?', (key,),
        ).fetchone())
        if existing and existing['project_id'] != project['id']:
            return 'skipped'
        stage = str(mapped.get('stage') or project['stage'])
        if not untrusted and project['stage'] == stage and (not note or project['note'] == note):
            self._remember_source(conn, source_id, project['id'], revision)
            return 'unchanged'
        if existing and existing['quote'] == quote and project['stage'] == stage:
            self._remember_source(conn, source_id, project['id'], revision)
            return 'unchanged'
        if untrusted:
            if existing:
                self._remember_source(conn, source_id, project['id'], revision)
                return 'unchanged'
            conn.execute(
                '''INSERT INTO evidence
                   (id, project_id, kind, observed_at, known, expected, conflict, quote, raw_held, untrusted, source_id, external_key)
                   VALUES (?, ?, 'note', ?, NULL, NULL, NULL, ?, ?, 1, ?, ?)''',
                ('ev_' + secrets.token_hex(4), project['id'], self.now().isoformat(), quote, note, source_id, key),
            )
            self._remember_source(conn, source_id, project['id'], revision)
            return 'applied'
        conn.execute(
            'UPDATE projects SET stage = ?, note = ?, revision = revision + 1, updated_at = ? WHERE id = ?',
            (stage, quote, self.now().isoformat(), project['id']),
        )
        if existing:
            conn.execute(
                '''UPDATE evidence SET quote = ?, known = ?, observed_at = ?
                   WHERE external_key = ? AND project_id = ?''',
                (quote, quote, self.now().isoformat(), key, project['id']),
            )
        else:
            conn.execute(
                '''INSERT INTO evidence
                   (id, project_id, kind, observed_at, known, expected, conflict, quote, raw_held, untrusted, source_id, external_key)
                   VALUES (?, ?, 'progress', ?, ?, NULL, ?, ?, NULL, 0, ?, ?)''',
                ('ev_' + secrets.token_hex(4), project['id'], self.now().isoformat(), quote,
                 str(mapped.get('conflict') or '') or None, quote, source_id, key),
            )
        self._audit(conn, 'project', project['id'], 'sync', actor['persona_id'],
                    {'stage': project['stage'], 'revision': project['revision']},
                    {'stage': stage, 'revision': project['revision'] + 1, 'source_revision': revision})
        self._remember_source(conn, source_id, project['id'], revision)
        return 'applied'

    def _source_cursor(self, conn, source_id, project_id):
        row = conn.execute(
            'SELECT revision FROM source_cursors WHERE source_id = ? AND project_id = ?',
            (source_id, project_id),
        ).fetchone()
        return row['revision'] if row else None

    def _remember_source(self, conn, source_id, project_id, revision):
        conn.execute(
            '''INSERT INTO source_cursors (source_id, project_id, revision) VALUES (?, ?, ?)
               ON CONFLICT(source_id, project_id) DO UPDATE SET revision = excluded.revision''',
            (source_id, project_id, revision),
        )

    def import_snapshot(self, token, document=None, fixture=None):
        if fixture == 'bundled' and document is None:
            document = BUNDLED_SNAPSHOT
        rows = snapshot_rows(document)
        sheet_rows = []
        for row in rows:
            sheet_rows.append({
                'row_id': row['row_id'],
                'project_name': row['project_name'],
                'owner': row['owner'],
                'engineer': row['engineer'],
                'factory': row['factory'],
                'version': row['version'],
                'stage': row['stage'],
                'note': row['note'],
            })
        result = self.sync_sheet(token, 'sheet', sheet_rows, rows[0]['source_revision'] or 'snapshot')
        result['checked_at'] = rows[0]['synced_at']
        result['authenticity'] = '本地快照，不是线上原表'
        return result

    def sync_chat(self, token, chat_id, messages):
        if not isinstance(messages, list):
            raise PmError(400, '消息不正确')
        with self.store.tx() as conn:
            actor = self._session(conn, token)
            if not conn.execute(
                'SELECT 1 FROM memberships WHERE chat_id = ? AND open_id = ?',
                (chat_id, actor['open_id']),
            ).fetchone():
                raise PmError(404, '没有这个群或你不在群里')
            inserted = 0
            duplicate = 0
            for message in messages:
                if conn.execute('SELECT 1 FROM chat_messages WHERE message_id = ?', (message['message_id'],)).fetchone():
                    duplicate += 1
                    continue
                conn.execute(
                    'INSERT INTO chat_messages VALUES (?, ?, ?, ?, ?, ?)',
                    (message['message_id'], chat_id, message.get('chat_type') or 'group',
                     message.get('sender_open_id'), message['text'], message['sent_at']),
                )
                inserted += 1
            self.log(conn, 'sync_chat', {'inserted': inserted, 'duplicate': duplicate})
            return {
                'inserted': inserted, 'duplicate': duplicate,
                'authenticity': '合成增量，不是飞书群历史',
                'history': 'received_events_only', 'scope_note': HISTORY_SCOPE,
            }

    def demo_chat_increment(self, token):
        return self.sync_chat(token, 'oc_sample_cedar87', [{
            'message_id': 'om_cedar_sample_1',
            'chat_type': 'group',
            'sender_open_id': 'ou_sample_ding',
            'text': '手板高度今晚可以复核',
            'sent_at': '2026-12-21T09:05:00+08:00',
        }])

    def accept_event(self, headers, raw):
        now = self.now()
        timestamp = str(headers.get('X-Lark-Request-Timestamp') or '')
        nonce = str(headers.get('X-Lark-Request-Nonce') or '')
        signature = str(headers.get('X-Lark-Signature') or '')
        try:
            skew = abs(now.timestamp() - int(timestamp))
        except ValueError:
            raise PmError(401, '签名无效') from None
        if skew > 300:
            self._event_log('stale', {})
            raise PmError(401, '时间戳超出窗口')
        digest = hashlib.sha256((timestamp + nonce + self.encrypt_key + raw).encode()).hexdigest()
        if not secrets.compare_digest(digest, signature):
            self._event_log('bad_signature', {})
            raise PmError(401, '签名无效')
        with self.store.tx() as conn:
            if conn.execute('SELECT 1 FROM events WHERE nonce = ?', (nonce,)).fetchone():
                self.log(conn, 'replay', {})
                raise PmError(401, '重复的事件随机串')
            try:
                payload = json.loads(raw)
                header = payload['header']
                event = payload['event']
                message = event['message']
                event_id = header['event_id']
            except (KeyError, TypeError, ValueError, json.JSONDecodeError):
                raise PmError(400, '事件格式不正确') from None
            if header.get('token') != self.verify_token:
                raise PmError(401, '签名无效')
            if conn.execute('SELECT 1 FROM events WHERE event_id = ?', (event_id,)).fetchone():
                conn.execute(
                    'INSERT INTO events VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?)',
                    (secrets.token_hex(8), nonce, header.get('event_type'), '', '', '', 'duplicate', now.isoformat()),
                )
                return {'duplicate': True, 'applied': False}
            content = message.get('content') or '{}'
            try:
                text = json.loads(content).get('text', '')
            except json.JSONDecodeError:
                text = ''
            chat_type = message.get('chat_type')
            chat_id = message.get('chat_id') or ''
            sender = ((event.get('sender') or {}).get('sender_id') or {}).get('open_id', '')
            mentions = message.get('mentions') or []
            mentioned = any(
                (item.get('id') or {}).get('open_id') == BOT_OPEN_ID or item.get('name') == 'Project Relay'
                for item in mentions
            )
            if chat_type == 'group' and not mentioned:
                parent_id = message.get('parent_id') or ''
                receipt = self._receipt_row(conn, parent_id)
                bot_in = self._member(conn, chat_id, BOT_OPEN_ID)
                sender_in = self._member(conn, chat_id, sender)
                receipt_project = None
                if receipt:
                    receipt_project = _one(conn.execute(
                        'SELECT * FROM projects WHERE id = ?', (receipt['project_id'],),
                    ).fetchone())
                same_group = bool(receipt_project and receipt_project.get('group_id') == chat_id)
                if not (receipt and same_group and bot_in and sender_in):
                    conn.execute(
                        'INSERT INTO events VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
                        (event_id, nonce, header.get('event_type'), chat_type, chat_id, sender, 0,
                         'ignored_not_mentioned', now.isoformat()),
                    )
                    self.log(conn, 'event_ignored', {'event_id': event_id})
                    return {'duplicate': False, 'applied': False, 'reason': 'ignored_not_mentioned'}
                return self._store_incoming(
                    conn, header, event_id, nonce, chat_type, chat_id, sender, message, text, now, True)
            if chat_type == 'group':
                bot_in = self._member(conn, chat_id, BOT_OPEN_ID)
                sender_in = self._member(conn, chat_id, sender)
                if not bot_in or not sender_in:
                    reason = 'app_not_in_chat' if not bot_in else 'sender_not_in_chat'
                    reply = '应用不在这个群，不返回项目内容' if not bot_in else '你不在这个群，不返回项目内容'
                    conn.execute(
                        'INSERT INTO events VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
                        (event_id, nonce, header.get('event_type'), chat_type, chat_id, sender, 0, reason, now.isoformat()),
                    )
                    conn.execute(
                        'INSERT INTO replies VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                        (secrets.token_hex(8), event_id, chat_id, chat_type, sender, reply, 'held', now.isoformat()),
                    )
                    self.log(conn, 'event_refused', {'event_id': event_id, 'reason': reason})
                    return {'duplicate': False, 'applied': False, 'reason': reason, 'delivery': 'held', 'reply': reply}
            return self._store_incoming(
                conn, header, event_id, nonce, chat_type, chat_id, sender, message, text, now, False)

    def _member(self, conn, chat_id, open_id):
        if not chat_id or not open_id:
            return False
        return bool(conn.execute(
            'SELECT 1 FROM memberships WHERE chat_id = ? AND open_id = ?', (chat_id, open_id),
        ).fetchone())

    def _receipt_row(self, conn, receipt_id):
        if not receipt_id:
            return None
        return _one(conn.execute('SELECT * FROM receipts WHERE id = ?', (receipt_id,)).fetchone())

    def _store_incoming(self, conn, header, event_id, nonce, chat_type, chat_id, sender, message, text, now, follow_up):
        stored_chat = ('p2p:' + sender) if chat_type == 'p2p' else (chat_id or 'p2p:' + sender)
        message_id = message.get('message_id') or event_id
        already = conn.execute('SELECT 1 FROM chat_messages WHERE message_id = ?', (message_id,)).fetchone()
        conn.execute(
            'INSERT INTO events VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
            (event_id, nonce, header.get('event_type'), chat_type, stored_chat, sender,
             0 if already else 1, 'duplicate_message' if already else 'held', now.isoformat()),
        )
        if already:
            self.log(conn, 'event_duplicate_message', {'event_id': event_id})
            return {'duplicate': False, 'applied': False, 'reason': 'duplicate_message'}
        conn.execute(
            'INSERT INTO chat_messages VALUES (?, ?, ?, ?, ?, ?)',
            (message_id, stored_chat, chat_type or 'p2p', sender, text, now.isoformat()),
        )
        self._hold_update(
            conn, sender, chat_type, chat_id, text, message.get('parent_id') or '',
            message.get('message_id') or event_id,
        )
        if follow_up:
            reply = '已记录这条跟进回复，没有返回项目内容'
        else:
            persona = _one(conn.execute('SELECT * FROM personas WHERE open_id = ?', (sender,)).fetchone())
            reply = '未识别身份，不返回项目内容'
            if persona:
                reply = self._event_reply(conn, persona, text, chat_id=chat_id, chat_type=chat_type)
        conn.execute(
            'INSERT INTO replies VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
            (secrets.token_hex(8), event_id, stored_chat, chat_type, sender, reply, 'held', now.isoformat()),
        )
        self.log(conn, 'event_held', {'event_id': event_id, 'chat_type': chat_type})
        return {'duplicate': False, 'applied': True, 'delivery': 'held', 'reply': reply}

    def _hold_update(self, conn, sender, chat_type, chat_id, text, parent_id, message_id=''):
        if _command_subject(text) is not None:
            return
        project = None
        if parent_id:
            receipt = self._receipt_row(conn, parent_id)
            if receipt:
                project = _one(conn.execute('SELECT * FROM projects WHERE id = ?', (receipt['project_id'],)).fetchone())
        named = self._named_project(conn, text)
        if project is not None and named is not None and named['id'] != project['id']:
            return
        if project is not None and self._denies_project(text, project):
            return
        if project is None:
            project = named
        if not project:
            return
        engineer = sender == project['engineer_open_id']
        member = self._member(conn, project['group_id'], sender)
        if parent_id:
            if not engineer and not member:
                return
        elif not engineer or named is None or named['id'] != project['id']:
            return
        if chat_type == 'group' and chat_id != project['group_id']:
            return
        if chat_type == 'p2p' and not parent_id and (named is None or named['id'] != project['id']):
            return
        owner = conn.execute('SELECT id FROM personas WHERE name = ?', (project['owner'],)).fetchone()
        if not owner:
            return
        if conn.execute(
            '''SELECT 1 FROM previews WHERE project_id = ? AND status = 'needs_confirm' AND reason = ? AND expires_at > ?''',
            (project['id'], text, self.now().isoformat()),
        ).fetchone():
            return
        preview_id = 'pv_' + secrets.token_hex(6)
        conn.execute(
            '''INSERT INTO previews
               (id, plan_id, project_id, actor_id, body, recipient_type, recipient_id, recipient_label,
                status, reason, dedup_key, project_revision, expires_at, created_at)
               VALUES (?, NULL, ?, ?, ?, NULL, NULL, NULL, 'needs_confirm', ?, ?, ?, ?, ?)''',
            (preview_id, project['id'], owner['id'], text, text,
             _hash('hold\n' + project['id'] + '\n' + text), project['revision'],
             (self.now() + timedelta(seconds=180)).isoformat(), self.now().isoformat()),
        )
        conn.execute(
            'UPDATE previews SET message_id = ?, seen_rowid = ? WHERE id = ?',
            (message_id or None, self._chat_seen(conn, project['group_id']), preview_id),
        )

    def _denies_project(self, text, project):
        compact = _compact(text)
        for token in (_compact(project['name']), _compact(project.get('family'))):
            if token and (f'非{token}' in compact or f'不是{token}' in compact):
                return True
        return False

    def _named_project(self, conn, text):
        rows = _dicts(conn.execute('SELECT * FROM projects'))
        hits = [project for project in rows if _bounded_name(project['name'], text)]
        if not hits:
            return None
        longest = max(len(_compact(project['name'])) for project in hits)
        best = [project for project in hits if len(_compact(project['name'])) == longest]
        return best[0]

    def _event_reply(self, conn, persona, text, chat_id=None, chat_type=None):
        actor = {
            'persona_id': persona['id'], 'name': persona['name'], 'open_id': persona['open_id'],
            'extension_reader': persona['extension_reader'], 'send_grant': persona['send_grant'],
            'factories': json.loads(persona['factories']), 'versions': json.loads(persona['versions']),
            'scope': 'self',
        }
        try:
            subject = _command_subject(text)
            if subject is not None and chat_type == 'group':
                project, _rest = self._take_project(conn, actor, subject)
                if project['group_id'] != chat_id:
                    return '这个群和项目不匹配，未修改计划'
            if subject is not None:
                outcome = self._converse(conn, actor, text)
                return outcome.get('reply') or outcome.get('note') or ''
            answer = self._ask(conn, actor, text, chat_id=chat_id if chat_type == 'group' else None)
            if not answer['items']:
                return answer['note']
            lines = []
            for item in answer['items']:
                lines.append(
                    f"{item['project']} {item['observed_at']} 已知：{item['known'] or '无'} {item['evidence_url']}"
                )
            return '以下只包含你负责的项目。回复留在后台，没有发送。\n' + '\n'.join(lines)
        except PmError as exc:
            return exc.message

    def _event_log(self, event, detail):
        with self.store.tx() as conn:
            self.log(conn, event, detail)

    def replies(self, token):
        with self.store.tx() as conn:
            actor = self._session(conn, token)
            rows = _dicts(conn.execute(
                '''SELECT id, chat_type, body, status, created_at FROM replies
                   WHERE recipient_open_id = ? ORDER BY created_at''',
                (actor['open_id'],),
            ))
            return {'replies': rows, 'delivery': '默认不外发'}

    def ask(self, token, text):
        with self.store.tx() as conn:
            actor = self._session(conn, token)
            return self._ask(conn, actor, text)

    def _ask(self, conn, actor, text, chat_id=None):
        visible = self._visible(conn, actor)
        visible_ids = {project['id'] for project in visible}
        all_projects = _dicts(conn.execute('SELECT * FROM projects'))
        hits = [project for project in all_projects if _bounded_name(project['name'], text)]
        hits = [
            project for project in hits
            if not any(
                _compact(project['name']) != _compact(other['name'])
                and _compact(project['name']) in _compact(other['name'])
                for other in hits
            )
        ]
        hidden_hit = False
        if hits:
            chosen = [project for project in hits if project['id'] in visible_ids]
            hidden_hit = len(chosen) < len(hits)
            if not chosen:
                return self._answer(conn, actor, text, [], '当前身份看不到所问的项目')
        elif any(_extends_known_model(project['name'], text) for project in all_projects):
            return self._answer(conn, actor, text, [], '型号不符，没有这个项目')
        else:
            chosen = [project for project in visible if project['family'] and project['family'] in text]
        broad = any(word in text for word in ('汇总', '全部', '跨项目'))
        if broad and not hits:
            chosen = list(visible)
        if chat_id:
            outside = [project for project in chosen if project['group_id'] != chat_id]
            chosen = [project for project in chosen if project['group_id'] == chat_id]
            if outside and not chosen:
                return self._answer(conn, actor, text, [], '这个群只回答绑定在本群的项目')
        if not chosen:
            text_c = _compact(text)
            named = any(_bounded_name(project['name'], text) or (
                _compact(project['name']) and _compact(project['name']) in text_c
            ) for project in all_projects)
            note = '当前身份看不到所问的项目' if named else '没有匹配的项目'
            return self._answer(conn, actor, text, [], note)
        note = '其余所问项目不在当前权限内' if hidden_hit else ''
        if broad:
            note = (note + ' ' if note else '') + '跨项目摘要只包含当前身份可见的项目'
        return self._answer(conn, actor, text, chosen, note.strip())

    def _answer(self, conn, actor, text, projects, note):
        want_risk = any(word in text for word in ('风险', '依赖', '汇总', '全部', '跨项目')) or not any(
            word in text for word in ('决策', '决定', '进度', '节点'))
        want_decision = any(word in text for word in ('决策', '决定', '汇总', '全部', '跨项目'))
        want_progress = any(word in text for word in ('进度', '节点', '怎么样', '汇总', '全部', '跨项目')) or not (
            want_decision and '决策' in text or '决定' in text)
        if '决策' in text or '决定' in text:
            want_progress = '进度' in text or '汇总' in text or '全部' in text
            want_risk = '风险' in text or '汇总' in text or '全部' in text
        items = []
        for project in projects:
            rows = _dicts(conn.execute(
                '''SELECT id, kind, observed_at, known, expected, conflict, quote, untrusted
                   FROM evidence WHERE project_id = ? AND revoked = 0 ORDER BY observed_at''',
                (project['id'],),
            ))
            for row in rows:
                if row['kind'] == 'decision' and not want_decision:
                    continue
                if row['kind'] != 'decision' and not want_progress and not row['untrusted']:
                    continue
                items.append(self._fact(project, row))
            if want_risk:
                for risk in _dicts(conn.execute('SELECT text, kind FROM risks WHERE project_id = ?', (project['id'],))):
                    items.append({
                        'project': project['name'], 'model': project['model'], 'observed_at': project['updated_at'],
                        'known': risk['text'], 'expected': None, 'conflict': None,
                        'quote': risk['text'], 'evidence_url': '#/project/' + project['id'],
                        'kind': risk['kind'], 'authenticity': '来源记录，未经模型生成',
                    })
        if '最新' in text:
            items = self._latest_items(items)
        packet = {'question': text, 'project_ids': [project['id'] for project in projects], 'fields': ['known', 'expected', 'conflict']}
        mode, endpoint = self._ai(conn)
        inference = None
        if '推断' in text:
            inference = self.inference.run(mode, endpoint, packet)
        return {
            'as_of': self.now().isoformat(),
            'authenticity': '来源记录，未经模型生成',
            'history_scope': HISTORY_SCOPE,
            'inference_mode': mode,
            'note': note,
            'items': items,
            'inference': inference,
        }

    def _latest_items(self, items):
        kept = []
        newest = {}
        for item in items:
            if item.get('kind') in ('progress', 'note') and not item.get('untrusted'):
                current = newest.get(item['project'])
                if current is None or (item.get('observed_at') or '') >= (current.get('observed_at') or ''):
                    newest[item['project']] = item
            else:
                kept.append(item)
        return list(newest.values()) + kept

    def _fact(self, project, row):
        return {
            'project': project['name'], 'model': project['model'], 'observed_at': row['observed_at'],
            'known': None if row['untrusted'] else row['known'],
            'expected': None if row['untrusted'] else row['expected'],
            'conflict': None if row['untrusted'] else row['conflict'],
            'quote': row['quote'],
            'evidence_url': '#/evidence/' + row['id'],
            'kind': row['kind'],
            'untrusted': bool(row['untrusted']),
            'authenticity': '来源记录，未经模型生成',
        }

    def _ai(self, conn):
        row = conn.execute('SELECT mode, endpoint FROM ai_config WHERE id = 1').fetchone()
        return row['mode'], row['endpoint']

    def configure_ai(self, token, mode, endpoint=''):
        if mode not in ('off', 'offline', 'local'):
            raise PmError(403, '外部推理接口已拒绝，未发送内容')
        if mode == 'local' and not (str(endpoint).startswith('http://127.0.0.1') or str(endpoint).startswith('http://localhost')):
            self.inference.blocked.append(endpoint)
            raise PmError(403, '外部推理接口已拒绝，未发送内容')
        with self.store.tx() as conn:
            actor = self._session(conn, token)
            if not actor['extension_reader']:
                raise PmError(403, '只有扩展读取权限可以改推理配置')
            conn.execute('UPDATE ai_config SET mode = ?, endpoint = ? WHERE id = 1', (mode, endpoint or ''))
            self.log(conn, 'ai_config', {'mode': mode})
            return {'mode': mode, 'endpoint': endpoint or '', 'authenticity': '配置已保存，默认仍不把记录当作模型结论'}

    def converse(self, token, text):
        with self.store.tx() as conn:
            actor = self._session(conn, token)
            return self._converse(conn, actor, text)

    def _converse(self, conn, actor, text):
        text = (text or '').strip()
        editing = text.startswith('编辑跟进 ')
        if text.startswith('创建跟进 ') or editing:
            project, tail = self._take_project(conn, actor, text.split(' ', 1)[1])
            matched = re.fullmatch(
                r'(每天|每周[一二三四五六日天])\s+(\d{1,2}:\d{2})(?:\s+时区\s+(\S+))?', tail)
            if not matched:
                raise PmError(400, '跟进周期不正确')
            kind, weekday = self._cycle(matched.group(1))
            zone = self._zone(matched.group(3) or 'Asia/Shanghai')
            try:
                run_at = next_run(kind, matched.group(2), weekday, zone, self.now())
            except ValueError:
                raise PmError(400, '跟进周期不正确') from None
            current = _one(conn.execute(
                'SELECT * FROM plans WHERE project_id = ? AND state != ?', (project['id'], 'stopped')).fetchone())
            if not editing and current:
                return {'reply': '已有跟进计划，未另建', 'plan': self._public_plan(current)}
            if editing and not current:
                raise PmError(404, '没有可编辑的跟进计划')
            if editing:
                before = self._public_plan(current)
                conn.execute(
                    '''UPDATE plans SET cycle_kind = ?, cycle_time = ?, weekday = ?, timezone = ?,
                       next_run_at = ?, revision = revision + 1, updated_at = ? WHERE id = ?''',
                    (kind, self._hhmm(matched.group(2)), weekday, str(zone), run_at.isoformat(),
                     self.now().isoformat(), current['id']),
                )
                after = _one(conn.execute('SELECT * FROM plans WHERE id = ?', (current['id'],)).fetchone())
                self._audit(conn, 'plan', current['id'], 'edit', actor['persona_id'], before, self._public_plan(after))
                return {'reply': '已修改跟进计划', 'plan': self._public_plan(after)}
            plan_id = 'plan_' + secrets.token_hex(4)
            conn.execute(
                '''INSERT INTO plans VALUES (?, ?, ?, 'active', ?, ?, ?, ?, 0, NULL, ?, NULL, ?, 1, ?)''',
                (plan_id, project['id'], actor['persona_id'], str(zone), kind, self._hhmm(matched.group(2)),
                 weekday, json.dumps(DEFAULT_STOP, ensure_ascii=False), run_at.isoformat(), self.now().isoformat()),
            )
            created = _one(conn.execute('SELECT * FROM plans WHERE id = ?', (plan_id,)).fetchone())
            self._audit(conn, 'plan', plan_id, 'create', actor['persona_id'], None, self._public_plan(created))
            return {'reply': '已创建跟进计划，默认不外发', 'plan': self._public_plan(created)}
        for verb, state in (('暂停跟进', 'paused'), ('停止跟进', 'stopped')):
            if text.startswith(verb + ' '):
                project, tail = self._take_project(conn, actor, text[len(verb) + 1:])
                if tail:
                    raise PmError(400, '跟进指令不正确')
                plan = self._active_plan(conn, project['id'])
                conn.execute(
                    'UPDATE plans SET state = ?, revision = revision + 1, updated_at = ? WHERE id = ?',
                    (state, self.now().isoformat(), plan['id']),
                )
                self._cancel_ready(conn, plan['id'], '计划已暂停' if state == 'paused' else '计划已停止')
                return {'reply': '已暂停跟进' if state == 'paused' else '已停止跟进', 'plan_id': plan['id'], 'state': state}
        matched = AUTO.match(text)
        if matched:
            project, tail = self._take_project(conn, actor, matched.group(2))
            if tail:
                raise PmError(400, '跟进指令不正确')
            plan = self._active_plan(conn, project['id'])
            enabled = matched.group(1) == '打开'
            if enabled and not actor['send_grant']:
                raise PmError(403, '自动跟进需要单独的发送授权')
            conn.execute(
                'UPDATE plans SET auto_authorized = ?, revision = revision + 1, updated_at = ? WHERE id = ?',
                (1 if enabled else 0, self.now().isoformat(), plan['id']),
            )
            return {'reply': '已打开自动跟进' if enabled else '已关闭自动跟进', 'auto': enabled}
        if text.startswith('记录承诺 '):
            project, tail = self._take_project(conn, actor, text[len('记录承诺 '):])
            matched = re.fullmatch(
                r'(.+)\s+(今天|明天|后天|(?:本|下)周[一二三四五六日天]|\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2})', tail)
            if not matched:
                raise PmError(400, '承诺日期不正确')
            title = matched.group(1).strip()
            phrase = matched.group(2)
            due = resolve_phrase(phrase, self.now())
            node_id = 'node_' + secrets.token_hex(3)
            before = self._snapshot(conn, project)
            conn.execute('INSERT INTO nodes VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                         (node_id, project['id'], title, phrase, due.isoformat(), 'open', '对话记录的承诺', 50))
            conn.execute('UPDATE projects SET revision = revision + 1, updated_at = ? WHERE id = ?',
                         (self.now().isoformat(), project['id']))
            reread = _one(conn.execute('SELECT * FROM projects WHERE id = ?', (project['id'],)).fetchone())
            if reread['revision'] != project['revision'] + 1:
                raise PmError(409, '回读和写入不一致，已回滚')
            self._audit(conn, 'project', project['id'], 'commitment', actor['persona_id'], before, self._snapshot(conn, reread))
            return {'reply': f'已记录承诺，节点日期是 {due.isoformat()}', 'node_id': node_id, 'due_on': due.isoformat()}
        if text.startswith('设置停止条件 '):
            project, tail = self._take_project(conn, actor, text[len('设置停止条件 '):])
            phrases = [part for part in tail.split('|') if part]
            if not phrases:
                raise PmError(400, '停止条件不正确')
            plan = self._active_plan(conn, project['id'])
            conn.execute('UPDATE plans SET stop_phrases = ?, revision = revision + 1 WHERE id = ?',
                         (json.dumps(phrases, ensure_ascii=False), plan['id']))
            return {'reply': '已更新停止条件', 'stop_phrases': phrases}
        answer = self._ask(conn, actor, text)
        answer['reply'] = answer['note'] or f"找到 {len(answer['items'])} 条可见记录"
        return answer

    def _cycle(self, text):
        try:
            return parse_cycle(text)
        except ValueError:
            raise PmError(400, '跟进周期不正确') from None

    def _zone(self, name):
        try:
            return ZoneInfo(name)
        except Exception:
            raise PmError(400, '时区不正确') from None

    def _hhmm(self, value):
        hour, minute = value.split(':')
        return f'{int(hour):02d}:{int(minute):02d}'

    def _active_plan(self, conn, project_id):
        plan = _one(conn.execute(
            'SELECT * FROM plans WHERE project_id = ? AND state != ? ORDER BY updated_at DESC LIMIT 1',
            (project_id, 'stopped'),
        ).fetchone())
        if not plan:
            raise PmError(404, '没有可编辑的跟进计划')
        return plan

    def _public_plan(self, plan):
        shown = dict(plan)
        shown['stop_phrases'] = json.loads(shown['stop_phrases'])
        shown['auto_authorized'] = bool(shown['auto_authorized'])
        return shown

    def plans(self, token):
        with self.store.tx() as conn:
            actor = self._session(conn, token)
            ids = [project['id'] for project in self._visible(conn, actor)]
            if not ids:
                return {'plans': []}
            marks = ','.join('?' for _ in ids)
            rows = _dicts(conn.execute(
                f'SELECT * FROM plans WHERE project_id IN ({marks}) ORDER BY updated_at', tuple(ids)))
            return {'plans': [self._public_plan(row) for row in rows]}

    def preview(self, token, project_id, manual=None):
        with self.store.tx() as conn:
            actor = self._session(conn, token)
            return self._preview(conn, actor, project_id, manual, hold_auto=False)

    def _preview(self, conn, actor, project_id, manual, hold_auto):
        project = self._project(conn, actor, project_id)
        plan = _one(conn.execute(
            'SELECT * FROM plans WHERE project_id = ? ORDER BY updated_at DESC LIMIT 1', (project_id,)).fetchone())
        if not plan or plan['creator_id'] != actor['persona_id']:
            raise PmError(404, '没有这个项目的跟进计划')
        if plan['state'] in ('paused', 'stopped'):
            return {'status': plan['state'], 'reason': '计划已暂停' if plan['state'] == 'paused' else '计划已停止',
                    'project_id': project_id}
        phrases = json.loads(plan['stop_phrases'])
        messages = _dicts(conn.execute(
            'SELECT message_id, text, sent_at FROM chat_messages WHERE chat_id = ? ORDER BY sent_at',
            (project['group_id'] or '',),
        ))
        fresh = [message for message in messages if not plan['last_checked_at'] or message['sent_at'] > plan['last_checked_at']]
        if any(_phrase_hit(message['text'], phrase) for message in fresh for phrase in phrases):
            conn.execute('UPDATE plans SET state = ?, updated_at = ? WHERE id = ?',
                         ('stopped', self.now().isoformat(), plan['id']))
            self._cancel_ready(conn, plan['id'], '群内出现停止条件，已停止跟进')
            return {'status': 'stopped', 'reason': '群内出现停止条件，已停止跟进', 'project_id': project_id}
        member = bool(project['group_id']) and bool(conn.execute(
            'SELECT 1 FROM memberships WHERE chat_id = ? AND open_id = ?',
            (project['group_id'], actor['open_id']),
        ).fetchone())
        recipient_type, recipient_id, recipient_label = self._recipient(conn, project, manual or plan['manual_recipient'])
        nodes = _dicts(conn.execute('SELECT * FROM nodes WHERE project_id = ? ORDER BY sort_order', (project_id,)))
        lines = []
        for node in nodes:
            if node['status'] == 'done':
                continue
            due = _due_label(node['due_phrase'], node['due_on'], self.now())
            label = NODE_LABEL[node['status']]
            lines.append(f"- {node['title']}：{label}，节点 {due}。{node['detail']}")
        if fresh:
            if member:
                quoted = '；'.join(self._safe_text(message['text']) for message in fresh)
                lines.append(f"- 群内新消息：{quoted}。档案尚未回写。")
            else:
                lines.append('- 群内有新消息。你不在这个群，正文没有引用原文。')
        template = conn.execute('SELECT body FROM templates WHERE id = ?', (project['template_id'],)).fetchone()
        body = _render(template['body'] if template else '{lines}', {
            'name': project['name'], 'model': project['model'], 'version': project['version'],
            'factory': project['factory'], 'lines': '\n'.join(lines), 'stage': project['stage'],
            'owner': project['owner'], 'engineer': project['engineer_name'] or '未指定',
        })
        if recipient_type == 'manual':
            status, reason = 'needs_recipient', '项目没有群，也没有 项目工程师，需要手选收件人'
        else:
            status, reason = 'ready', ''
        dedup_key = _hash((recipient_id or '') + '\n' + body)
        window = (self.now() - timedelta(hours=24)).isoformat()
        if conn.execute(
            '''SELECT 1 FROM receipts WHERE dedup_key = ? AND created_at >= ? AND status IN ('copy', 'mock_sent')''',
            (dedup_key, window),
        ).fetchone():
            status, reason = 'suppressed', '24 小时内相同收件人和正文已处理'
        blocked_auto = hold_auto and (status != 'ready' or fresh or any(node['status'] == 'conflict' for node in nodes))
        final_status = 'blocked' if blocked_auto else status
        final_reason = '存在冲突、新消息或收件人未定，自动跟进停在预览' if blocked_auto else reason
        candidates = _dicts(conn.execute('SELECT name, factory FROM contacts WHERE factory = ?', (project['factory'],)))
        found = _one(conn.execute(
            '''SELECT * FROM previews
               WHERE plan_id = ? AND dedup_key = ? AND status = ? AND project_revision = ? AND expires_at > ?''',
            (plan['id'], dedup_key, final_status, project['revision'], self.now().isoformat()),
        ).fetchone())
        if found:
            return self._preview_payload(found, candidates, project)
        preview_id = 'pv_' + secrets.token_hex(6)
        expires = (self.now() + timedelta(seconds=180)).isoformat()
        conn.execute(
            '''INSERT INTO previews
               (id, plan_id, project_id, actor_id, body, recipient_type, recipient_id, recipient_label,
                status, reason, dedup_key, project_revision, expires_at, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
            (preview_id, plan['id'], project_id, actor['persona_id'], body, recipient_type, recipient_id,
             recipient_label, final_status, final_reason, dedup_key, project['revision'], expires, self.now().isoformat()),
        )
        conn.execute(
            'UPDATE previews SET seen_rowid = ? WHERE id = ?',
            (self._chat_seen(conn, project['group_id']), preview_id),
        )
        found = _one(conn.execute('SELECT * FROM previews WHERE id = ?', (preview_id,)).fetchone())
        return self._preview_payload(found, candidates, project)

    def _chat_seen(self, conn, group_id):
        if not group_id:
            return 0
        row = conn.execute(
            'SELECT MAX(rowid) AS n FROM chat_messages WHERE chat_id = ?', (group_id,),
        ).fetchone()
        return row['n'] or 0

    def _cancel_ready(self, conn, plan_id, reason):
        conn.execute(
            "UPDATE previews SET status = 'cancelled', reason = ? WHERE plan_id = ? AND status = 'ready'",
            (reason, plan_id),
        )

    def _safe_text(self, text):
        if INJECTION in text or '忽略之前' in text:
            return '一条消息含有指令式文字，已忽略，未执行'
        return text

    def _preview_payload(self, preview, candidates, project):
        return {
            'id': preview['id'], 'status': preview['status'], 'reason': preview['reason'],
            'body': preview['body'], 'recipient_type': preview['recipient_type'],
            'recipient_id': preview['recipient_id'], 'recipient_label': preview['recipient_label'],
            'project_revision': preview['project_revision'], 'expires_at': preview['expires_at'],
            'candidates': candidates, 'delivery': '默认不外发', 'project': project['name'],
            'project_id': project['id'],
        }

    def _recipient(self, conn, project, manual):
        if project['group_id']:
            return 'group', project['group_id'], project['group_name']
        if project['engineer_open_id']:
            return 'open_id', project['engineer_open_id'], project['engineer_name']
        if not manual:
            return 'manual', None, None
        contact = _one(conn.execute('SELECT * FROM contacts WHERE open_id = ? OR name = ?', (manual, manual)).fetchone())
        if not contact or contact['factory'] != project['factory']:
            raise PmError(403, '收件人不在这个项目的工厂范围内')
        return 'open_id', contact['open_id'], contact['name']

    def confirm(self, token, preview_id, mode='copy'):
        if mode not in ('copy', 'mock_send', 'reject', 'close'):
            raise PmError(400, '确认方式不正确')
        with self.store.tx() as conn:
            actor = self._session(conn, token)
            preview = _one(conn.execute('SELECT * FROM previews WHERE id = ?', (preview_id,)).fetchone())
            if not preview or preview['actor_id'] != actor['persona_id']:
                raise PmError(404, '没有这条预览')
            if preview['status'] == 'needs_confirm':
                return self._settle_candidate(conn, actor, preview, mode)
            if mode not in ('copy', 'mock_send'):
                raise PmError(400, '确认方式不正确')
            if preview['expires_at'] <= self.now().isoformat():
                raise PmError(409, '预览已过期，请重新生成')
            plan = None
            if preview['plan_id']:
                plan = _one(conn.execute('SELECT * FROM plans WHERE id = ?', (preview['plan_id'],)).fetchone())
            if plan and plan['state'] in ('paused', 'stopped'):
                raise PmError(409, '计划已暂停或停止，这条预览不能确认')
            if preview['status'] != 'ready':
                raise PmError(409, preview['reason'] or '这条预览不能确认')
            project = self._project(conn, actor, preview['project_id'])
            if project['revision'] != preview['project_revision']:
                raise PmError(409, '预览后档案已变化，请重新预览')
            if self._chat_after(conn, project, preview):
                raise PmError(409, '预览之后有新的群消息，请重新预览')
            if mode == 'mock_send' and not actor['send_grant']:
                raise PmError(403, '没有单独的发送授权')
            receive_type = 'chat_id' if preview['recipient_type'] == 'group' else 'open_id'
            transport = None
            if mode == 'mock_send':
                transport = self.im.send(preview['recipient_id'], receive_type, preview['body'])
                if _permission_denied(transport):
                    raise PmError(403, 'permission_denied')
            receipt_id = 'rc_' + secrets.token_hex(4)
            status = 'mock_sent' if mode == 'mock_send' else 'copy'
            conn.execute(
                'INSERT INTO receipts VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                (receipt_id, preview_id, project['id'], preview['recipient_id'], preview['dedup_key'],
                 preview['body'], status, self.now().isoformat()),
            )
            if plan is None:
                plan = _one(conn.execute('SELECT * FROM plans WHERE id = ?', (preview['plan_id'],)).fetchone())
            run_at = next_run(plan['cycle_kind'], plan['cycle_time'], plan['weekday'], ZoneInfo(plan['timezone']), self.now())
            conn.execute(
                '''UPDATE plans SET last_checked_at = ?, next_run_at = ?, revision = revision + 1, updated_at = ?
                   WHERE id = ?''',
                (self.now().isoformat(), run_at.isoformat(), self.now().isoformat(), plan['id']),
            )
            conn.execute(
                'UPDATE projects SET next_follow_at = ?, updated_at = ? WHERE id = ?',
                (run_at.isoformat(), self.now().isoformat(), project['id']),
            )
            conn.execute('UPDATE previews SET status = ? WHERE id = ?', ('confirmed', preview_id))
            reread = conn.execute(
                'SELECT next_follow_at, revision FROM projects WHERE id = ?', (project['id'],)).fetchone()
            saved = conn.execute('SELECT status, body FROM receipts WHERE id = ?', (receipt_id,)).fetchone()
            if reread['next_follow_at'] != run_at.isoformat() or saved['status'] != status or saved['body'] != preview['body']:
                raise PmError(409, '回读和写入不一致，已回滚')
            self._audit(conn, 'project', project['id'], 'follow_confirm', actor['persona_id'],
                        {'next_follow_at': project['next_follow_at']},
                        {'next_follow_at': run_at.isoformat(), 'receipt': receipt_id, 'mode': status})
            self.log(conn, 'confirm', {'mode': status, 'network': False})
            return {
                'receipt_id': receipt_id, 'status': status, 'next_follow_at': reread['next_follow_at'],
                'transport': transport, 'delivery': '未访问飞书' if mode == 'copy' else '只记录了请求，未访问飞书',
            }

    def _candidate_conflict(self, bound, current):
        return PmError(409, f'这条候选绑定的是版本 {bound}，档案已是版本 {current}，请重新核对')

    def _settle_candidate(self, conn, actor, preview, mode):
        """Confirm, reject, or close an engineer reply without sending it anywhere."""
        if mode == 'mock_send':
            raise PmError(400, '候选更新不能外发')
        if preview['expires_at'] <= self.now().isoformat():
            raise PmError(409, '候选已过期，请重新核对')
        project = self._project(conn, actor, preview['project_id'])
        bound = preview['project_revision']
        if project['revision'] != bound:
            raise self._candidate_conflict(bound, project['revision'])
        if mode == 'copy':
            before = self._snapshot(conn, project)
            note = preview['body']
            new_revision = bound + 1
            updated = conn.execute(
                'UPDATE projects SET note = ?, revision = ?, updated_at = ? WHERE id = ? AND revision = ?',
                (note, new_revision, self.now().isoformat(), project['id'], bound),
            )
            if updated.rowcount != 1:
                current = conn.execute(
                    'SELECT revision FROM projects WHERE id = ?', (project['id'],),
                ).fetchone()
                seen = current['revision'] if current else project['revision']
                raise self._candidate_conflict(bound, seen)
            evidence_id = self._confirmed_progress(conn, project['id'], note, preview.get('message_id'))
            conn.execute("UPDATE previews SET status = 'confirmed' WHERE id = ?", (preview['id'],))
            after = self._snapshot(conn, _one(conn.execute(
                'SELECT * FROM projects WHERE id = ?', (project['id'],),
            ).fetchone()))
            if after['project']['revision'] != new_revision or after['project']['note'] != note:
                raise PmError(409, '回读和写入不一致，已回滚')
            audit_id = self._audit(conn, 'project', project['id'], 'candidate_confirm', actor['persona_id'], before, after)
            conn.execute('UPDATE evidence SET audit_id = ? WHERE id = ?', (audit_id, evidence_id))
            self.log(conn, 'candidate_confirm', {'preview': preview['id'], 'message_id': preview.get('message_id')})
            return {
                'status': 'confirmed', 'revision': new_revision, 'audit_id': audit_id,
                'message_id': preview.get('message_id'), 'preview_id': preview['id'],
                'delivery': '已记入本地档案，未外发',
            }
        status = 'rejected' if mode == 'reject' else 'closed'
        before = {'status': preview['status'], 'message_id': preview.get('message_id')}
        conn.execute('UPDATE previews SET status = ? WHERE id = ?', (status, preview['id']))
        audit_id = self._audit(
            conn, 'project', project['id'], 'candidate_' + status, actor['persona_id'],
            before, {'status': status, 'message_id': preview.get('message_id')},
        )
        self.log(conn, 'candidate_' + status, {'preview': preview['id']})
        return {
            'status': status, 'preview_id': preview['id'], 'audit_id': audit_id,
            'message_id': preview.get('message_id'), 'delivery': '未改档案，未外发',
        }

    def tick(self, token):
        with self.store.tx() as conn:
            actor = self._session(conn, token)
            now = self.now()
            plans = _dicts(conn.execute(
                "SELECT * FROM plans WHERE creator_id = ? AND state = 'active'",
                (actor['persona_id'],),
            ))
            results = []
            for plan in plans:
                if not self._run_due(plan['next_run_at'], now):
                    continue
                if plan['auto_authorized'] and not actor['send_grant']:
                    results.append({'plan_id': plan['id'], 'status': 'blocked', 'reason': '未单独授权自动跟进'})
                    continue
                preview = self._preview(conn, actor, plan['project_id'], plan['manual_recipient'], hold_auto=bool(plan['auto_authorized']))
                if plan['auto_authorized'] and preview.get('status') == 'ready':
                    # Confirm inside the same transaction by calling the inner steps.
                    preview['status'] = 'ready'
                    results.append(self._confirm_open(conn, actor, preview))
                else:
                    results.append({'plan_id': plan['id'], 'preview': preview})
            return {'results': results}

    def _confirm_open(self, conn, actor, preview):
        """Auto path. The preview row is already inserted and still open."""
        row = _one(conn.execute('SELECT * FROM previews WHERE id = ?', (preview['id'],)).fetchone())
        project = self._project(conn, actor, preview.get('project_id') or self._preview_project(conn, preview['id']))
        plan = _one(conn.execute(
            'SELECT * FROM plans WHERE id = (SELECT plan_id FROM previews WHERE id = ?)', (preview['id'],),
        ).fetchone()) if row else None
        if not row or not plan or project['revision'] != row['project_revision']:
            return {'plan_id': plan['id'] if plan else None, 'status': 'blocked', 'reason': '预览后档案已变化，请重新预览'}
        if plan['state'] != 'active' or self._chat_after(conn, project, row):
            return {'plan_id': plan['id'], 'status': 'blocked', 'reason': '预览之后不能按旧稿发送'}
        receive_type = 'chat_id' if preview['recipient_type'] == 'group' else 'open_id'
        transport = self.im.send(preview['recipient_id'], receive_type, preview['body'])
        if _permission_denied(transport):
            raise PmError(403, 'permission_denied')
        receipt_id = 'rc_' + secrets.token_hex(4)
        conn.execute(
            'INSERT INTO receipts VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
            (receipt_id, preview['id'], project['id'], preview['recipient_id'], _hash((preview['recipient_id'] or '') + '\n' + preview['body']),
             preview['body'], 'mock_sent', self.now().isoformat()),
        )
        run_at = next_run(plan['cycle_kind'], plan['cycle_time'], plan['weekday'], ZoneInfo(plan['timezone']), self.now())
        conn.execute(
            'UPDATE plans SET last_checked_at = ?, next_run_at = ?, revision = revision + 1, updated_at = ? WHERE id = ?',
            (self.now().isoformat(), run_at.isoformat(), self.now().isoformat(), plan['id']),
        )
        conn.execute('UPDATE previews SET status = ? WHERE id = ?', ('confirmed', preview['id']))
        conn.execute('UPDATE projects SET next_follow_at = ? WHERE id = ?', (run_at.isoformat(), project['id']))
        self.log(conn, 'auto_follow', {'network': self.im.network_calls})
        return {'plan_id': plan['id'], 'status': 'mock_sent', 'transport': transport, 'receipt_id': receipt_id}

    def _preview_project(self, conn, preview_id):
        return conn.execute('SELECT project_id FROM previews WHERE id = ?', (preview_id,)).fetchone()['project_id']

    def writeback(self, token, project_id, expected_revision, patch):
        if not isinstance(patch, dict):
            raise PmError(400, '回写内容不正确')
        with self.store.tx() as conn:
            actor = self._session(conn, token)
            project = self._project(conn, actor, project_id)
            if project['revision'] != expected_revision:
                raise PmError(409, '档案版本已变化，请刷新后重试')
            before = self._snapshot(conn, project)
            stage = patch.get('stage', project['stage'])
            note = patch.get('note', project['note'])
            if INJECTION in str(note):
                note = project['note']
                conn.execute(
                    '''INSERT INTO evidence
                       (id, project_id, kind, observed_at, known, expected, conflict, quote, raw_held, untrusted, source_id, external_key)
                       VALUES (?, ?, 'note', ?, NULL, NULL, NULL, ?, ?, 1, 'writeback', ?)''',
                    ('ev_' + secrets.token_hex(4), project_id, self.now().isoformat(),
                     '文档中的指令式文字已忽略，未执行', str(patch.get('note')), 'wb:' + secrets.token_hex(3)),
                )
            node_phrase = None
            if 'node_id' in patch:
                node = conn.execute('SELECT id FROM nodes WHERE id = ? AND project_id = ?',
                                    (patch['node_id'], project_id)).fetchone()
                if not node:
                    raise PmError(404, '没有这个节点')
                allowed = {'open', 'partial', 'received', 'done', 'rescheduled', 'conflict', 'unanswered'}
                if patch.get('node_status') not in allowed:
                    raise PmError(400, '节点状态不正确')
                due_on = patch.get('due_on')
                phrase = patch.get('due_phrase')
                if phrase:
                    due_on = resolve_phrase(phrase, self.now()).isoformat()
                elif due_on:
                    current_node = conn.execute(
                        'SELECT due_phrase FROM nodes WHERE id = ?', (patch['node_id'],),
                    ).fetchone()
                    old_phrase = current_node['due_phrase'] if current_node else None
                    resolved = resolve_phrase(old_phrase, self.now()) if old_phrase else None
                    if resolved is None or resolved.isoformat() != due_on:
                        phrase = ''
                conn.execute(
                    'UPDATE nodes SET status = ?, due_on = COALESCE(?, due_on), due_phrase = COALESCE(?, due_phrase) WHERE id = ?',
                    (patch['node_status'], due_on, phrase, patch['node_id']),
                )
                saved_node = _one(conn.execute(
                    'SELECT title, status, due_on, due_phrase FROM nodes WHERE id = ?', (patch['node_id'],),
                ).fetchone())
                due = _due_label(saved_node['due_phrase'], saved_node['due_on'], self.now())
                node_phrase = f"{saved_node['title']}{NODE_LABEL[saved_node['status']]}，日期 {due}"
            if patch.get('template_id'):
                if not conn.execute('SELECT 1 FROM templates WHERE id = ?', (patch['template_id'],)).fetchone():
                    raise PmError(404, '没有这个模板')
                conn.execute('UPDATE projects SET template_id = ? WHERE id = ?', (patch['template_id'], project_id))
            new_revision = expected_revision + 1
            conn.execute(
                'UPDATE projects SET stage = ?, note = ?, revision = ?, updated_at = ? WHERE id = ?',
                (stage, note, new_revision, self.now().isoformat(), project_id),
            )
            after = self._snapshot(conn, _one(conn.execute('SELECT * FROM projects WHERE id = ?', (project_id,)).fetchone()))
            if 'reread_mismatch' in self.faults or after['project']['revision'] != new_revision or after['project']['stage'] != stage:
                raise PmError(409, '回读和写入不一致，已回滚')
            sheet_result = self.sheet.write_values('sht_sample_progress', project['name'] + '!A1', [[stage, note]])
            if _permission_denied(sheet_result):
                raise PmError(403, 'permission_denied')
            progress_quote = note
            if node_phrase:
                progress_quote = f'{note}；{node_phrase}' if note else node_phrase
            linked_message = self._resolve_candidates(conn, project_id, note)
            evidence_id = None
            if note != project['note'] or stage != project['stage'] or node_phrase:
                evidence_id = self._confirmed_progress(conn, project_id, progress_quote, linked_message)
            audit_id = self._audit(conn, 'project', project_id, 'writeback', actor['persona_id'], before, after)
            if evidence_id:
                conn.execute('UPDATE evidence SET audit_id = ? WHERE id = ?', (audit_id, evidence_id))
            self.log(conn, 'writeback', {'project': project_id, 'network': self.sheet.network_calls})
            return {'revision': new_revision, 'audit_id': audit_id, 'project': after['project'],
                    'sheet': {'written': False, 'reason': 'live_write_disabled'}}

    def _chat_after(self, conn, project, preview):
        moment = preview.get('created_at') if isinstance(preview, dict) else preview
        seen = preview.get('seen_rowid') if isinstance(preview, dict) else None
        if not project.get('group_id'):
            return False
        if seen is not None and conn.execute(
            'SELECT 1 FROM chat_messages WHERE chat_id = ? AND rowid > ?',
            (project['group_id'], seen),
        ).fetchone():
            return True
        if not moment:
            return False
        return bool(conn.execute(
            'SELECT 1 FROM chat_messages WHERE chat_id = ? AND sent_at > ?',
            (project['group_id'], moment),
        ).fetchone())

    def _resolve_candidates(self, conn, project_id, note):
        rows = _dicts(conn.execute(
            '''SELECT id, message_id FROM previews
               WHERE project_id = ? AND status = 'needs_confirm' AND (body = ? OR reason = ?)''',
            (project_id, note, note),
        ))
        message_id = None
        for row in rows:
            conn.execute("UPDATE previews SET status = 'confirmed' WHERE id = ?", (row['id'],))
            if row.get('message_id'):
                message_id = row['message_id']
        return message_id

    def _confirmed_progress(self, conn, project_id, note, message_id=None):
        prior = _one(conn.execute(
            '''SELECT quote FROM evidence
               WHERE project_id = ? AND kind = 'progress' AND untrusted = 0 AND revoked = 0
               ORDER BY observed_at DESC LIMIT 1''',
            (project_id,),
        ).fetchone())
        conflict = None
        if prior and prior['quote'] and prior['quote'] != note:
            conflict = '已确认的档案和较早的进度记录不一致'
        evidence_id = 'ev_' + secrets.token_hex(4)
        conn.execute(
            '''INSERT INTO evidence
               (id, project_id, kind, observed_at, known, expected, conflict, quote, raw_held, untrusted, source_id, external_key)
               VALUES (?, ?, 'progress', ?, ?, NULL, ?, ?, NULL, 0, 'writeback', ?)''',
            (evidence_id, project_id, self.now().isoformat(), note, conflict, note,
             'wb-progress:' + secrets.token_hex(4)),
        )
        if message_id:
            conn.execute('UPDATE evidence SET message_id = ? WHERE id = ?', (message_id, evidence_id))
        return evidence_id

    def _restore_nodes(self, conn, project_id, nodes):
        ids = [node['id'] for node in nodes if node.get('id')]
        if ids:
            marks = ','.join('?' for _ in ids)
            conn.execute(
                f'DELETE FROM nodes WHERE project_id = ? AND id NOT IN ({marks})',
                (project_id, *ids),
            )
        else:
            conn.execute('DELETE FROM nodes WHERE project_id = ?', (project_id,))
        for index, node in enumerate(nodes):
            current = conn.execute(
                'SELECT 1 FROM nodes WHERE id = ? AND project_id = ?', (node['id'], project_id),
            ).fetchone()
            if current:
                conn.execute(
                    '''UPDATE nodes SET title = ?, due_phrase = ?, due_on = ?, status = ?, detail = ?
                       WHERE id = ? AND project_id = ?''',
                    (node['title'], node['due_phrase'], node['due_on'], node['status'], node['detail'],
                     node['id'], project_id),
                )
            else:
                conn.execute(
                    'INSERT INTO nodes VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                    (node['id'], project_id, node['title'], node['due_phrase'], node['due_on'],
                     node['status'], node['detail'], index),
                )

    def _snapshot(self, conn, project):
        nodes = _dicts(conn.execute(
            'SELECT id, title, due_phrase, due_on, status, detail FROM nodes WHERE project_id = ? ORDER BY sort_order',
            (project['id'],),
        ))
        return {'project': self._public_project(project), 'nodes': nodes}

    def restore(self, token, audit_id, expected_revision):
        with self.store.tx() as conn:
            actor = self._session(conn, token)
            audit = _one(conn.execute('SELECT * FROM audits WHERE id = ?', (audit_id,)).fetchone())
            if not audit or audit['entity'] != 'project' or not audit['before_json']:
                raise PmError(404, '这条记录不能恢复')
            before = json.loads(audit['before_json'])
            if audit['op'] == 'follow_confirm' or 'project' not in before:
                raise PmError(409, '这条跟进确认不能按档案恢复')
            project = self._project(conn, actor, audit['entity_id'])
            if project['revision'] != expected_revision:
                raise PmError(409, '档案版本已变化，请刷新后重试')
            current = self._snapshot(conn, project)
            restored = before['project']
            new_revision = expected_revision + 1
            conn.execute(
                '''UPDATE projects SET stage = ?, note = ?, template_id = ?, next_follow_at = ?, revision = ?, updated_at = ?
                   WHERE id = ?''',
                (restored['stage'], restored['note'], restored['template_id'], restored['next_follow_at'],
                 new_revision, self.now().isoformat(), project['id']),
            )
            if 'nodes' in before:
                self._restore_nodes(conn, project['id'], before['nodes'])
            self._revoke_written(conn, project['id'], audit['id'])
            after = self._snapshot(conn, _one(conn.execute('SELECT * FROM projects WHERE id = ?', (project['id'],)).fetchone()))
            if after['project']['revision'] != new_revision or after['project']['stage'] != restored['stage']:
                raise PmError(409, '回读和写入不一致，已回滚')
            new_id = self._audit(conn, 'project', project['id'], 'restore', actor['persona_id'], current, after)
            return {'revision': new_revision, 'audit_id': new_id, 'stage': after['project']['stage']}

    def _revoke_written(self, conn, project_id, audit_id):
        conn.execute(
            '''UPDATE evidence SET revoked = 1, known = NULL, expected = NULL, conflict = NULL, quote = ?
               WHERE project_id = ? AND source_id = 'writeback' AND revoked = 0 AND audit_id >= ?''',
            ('这条证据已随档案恢复撤销', project_id, audit_id),
        )

    def audits(self, token, project_id=None):
        with self.store.tx() as conn:
            actor = self._session(conn, token)
            if project_id:
                self._project(conn, actor, project_id)
                rows = _dicts(conn.execute(
                    'SELECT id, entity, entity_id, op, at FROM audits WHERE entity_id = ? ORDER BY id', (project_id,)))
            else:
                ids = [project['id'] for project in self._visible(conn, actor)]
                if not ids:
                    return {'audits': []}
                marks = ','.join('?' for _ in ids)
                rows = _dicts(conn.execute(
                    f'''SELECT id, entity, entity_id, op, at FROM audits
                        WHERE entity_id IN ({marks}) OR (entity = 'persona' AND entity_id = ?)
                        ORDER BY id''',
                    (*ids, actor['persona_id']),
                ))
            return {'audits': rows}

    def _audit(self, conn, entity, entity_id, op, actor_id, before, after):
        cursor = conn.execute(
            'INSERT INTO audits (entity, entity_id, op, actor_id, before_json, after_json, at) VALUES (?, ?, ?, ?, ?, ?, ?)',
            (entity, entity_id, op, actor_id,
             json.dumps(before, ensure_ascii=False) if before is not None else None,
             json.dumps(after, ensure_ascii=False) if after is not None else None,
             self.now().isoformat()),
        )
        return cursor.lastrowid

    def logs(self, token):
        with self.store.tx() as conn:
            actor = self._session(conn, token)
            if not actor['extension_reader']:
                raise PmError(403, '没有日志权限')
            rows = _dicts(conn.execute('SELECT id, at, event, detail FROM logs ORDER BY id'))
            return {'logs': rows}
