"""Real request shapes with the network path closed.

The classes keep the Feishu URL shapes and validate a local snapshot.
They never open a socket.
"""

from datetime import datetime
import json

from .errors import PmError

ACTIVE_SHEET = '项目进度'
IM_URL = 'https://open.feishu.cn/open-apis/im/v1/messages'
SHEET_URL = 'https://open.feishu.cn/open-apis/sheets/v2/spreadsheets/{token}/values'
TOKEN_URL = 'https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal'
DEMO_ENCRYPT_KEY = 'sample-encrypt-key'
DEMO_VERIFY_TOKEN = 'sample-verify-token'
BOT_OPEN_ID = 'ou_sample_bot'


class FeishuImAdapter:
    URL = IM_URL

    def __init__(self):
        self.network_calls = 0
        self.recorded = []

    def send(self, receive_id, receive_id_type, text):
        body = {
            'receive_id': receive_id,
            'msg_type': 'text',
            'content': json.dumps({'text': text}, ensure_ascii=False),
        }
        self.recorded.append({
            'url': self.URL + '?receive_id_type=' + receive_id_type,
            'body': body,
            'network': False,
        })
        return {'sent': False, 'local_only': True, 'reason': 'live_send_disabled'}


class FeishuSheetAdapter:
    URL = SHEET_URL

    def __init__(self):
        self.network_calls = 0
        self.recorded = []

    def write_values(self, spreadsheet_token, cell_range, values):
        self.recorded.append({
            'url': self.URL.format(token=spreadsheet_token),
            'range': cell_range,
            'values': values,
            'network': False,
        })
        return {'written': False, 'local_archive': True, 'reason': 'live_write_disabled'}


def snapshot_rows(document):
    """Validate a research snapshot the way the progress page does, then map rows."""
    if not isinstance(document, dict):
        raise PmError(400, '快照格式不正确')
    metadata = document.get('metadata')
    projects = document.get('projects')
    if not isinstance(metadata, dict) or not isinstance(projects, list):
        raise PmError(400, '快照格式不正确')
    if metadata.get('source_record_count') != len(projects):
        raise PmError(400, '快照条数和 metadata 不一致')
    try:
        synced = datetime.fromisoformat(metadata['last_successful_sync_at'])
    except (KeyError, TypeError, ValueError):
        raise PmError(400, '同步时间无法读取') from None
    if synced.tzinfo is None:
        raise PmError(400, '同步时间缺少时区')
    rows = []
    for project in projects:
        source = project.get('source_document') or {}
        if source.get('sheet') != ACTIVE_SHEET:
            raise PmError(400, '不是项目进度表')
        name = str(project.get('project_name') or '')
        if '未填项目名' in name:
            continue
        fields = project.get('source_fields') or []

        def field(header):
            return next((str(item.get('value') or '') for item in fields if item.get('header') == header), '')

        rows.append({
            'row_id': name,
            'project_name': name,
            'owner': str(project.get('owner') or '').lstrip('@').strip(),
            'engineer': field('项目工程师'),
            'factory': field('工厂'),
            'version': str(project.get('version') or ''),
            'stage': str(source.get('source_stage') or ''),
            'note': str(project.get('plain_summary') or ''),
            'synced_at': synced.isoformat(),
            'source_revision': str(metadata.get('source_revision') or ''),
        })
    if not rows:
        raise PmError(400, '快照里没有具名项目')
    return rows


class LocalInference:
    """Offline by default. A local endpoint is recorded and not contacted."""

    def __init__(self):
        self.calls = []
        self.blocked = []
        self.network_calls = 0

    def run(self, mode, endpoint, packet):
        if mode in (None, '', 'off', 'offline'):
            return None
        host_ok = isinstance(endpoint, str) and (
            endpoint.startswith('http://127.0.0.1') or endpoint.startswith('http://localhost'))
        if mode != 'local' or not host_ok:
            self.blocked.append(endpoint or mode)
            raise PmError(403, '外部推理接口已拒绝，未发送内容')
        safe = {
            'question': packet.get('question', ''),
            'project_ids': packet.get('project_ids', []),
            'fields': packet.get('fields', []),
        }
        self.calls.append(safe)
        return {
            'authenticity': '本地推理接口的返回，不是来源记录，不能当作事实',
            'text': '本地推理接口没有连接。这里不补充来源里没有的日期或结论。',
        }
