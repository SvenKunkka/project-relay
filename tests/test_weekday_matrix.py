"""Monday-anchored weekday phrases, including days earlier in the same week."""

from datetime import date, datetime, timedelta
import os
import unittest
from zoneinfo import ZoneInfo

from project_relay.clock import DEMO_NOW
from project_relay.dates import resolve_phrase
from project_relay.service import Service

os.environ.setdefault('PM_ENCRYPT_KEY', 'sample-encrypt-key')
os.environ.setdefault('PM_VERIFY_TOKEN', 'sample-verify-token')

PRODUCT = 'Grove HE'
WEEKDAYS = '一二三四五六日'
SHANGHAI = ZoneInfo('Asia/Shanghai')


def phrases(monday):
    """Yield today, phrase, and the date anchored on monday."""
    for delta in range(7):
        today = (monday + timedelta(days=delta)).date()
        for shift, prefix in ((0, '本周'), (7, '下周')):
            for index, label in enumerate(WEEKDAYS):
                expected = (monday + timedelta(days=shift + index)).date()
                yield today, prefix + label, expected


class WeekdayMatrix(unittest.TestCase):
    def test_ninety_eight_phrases_stay_inside_the_named_week(self):
        rows = list(phrases(DEMO_NOW))
        self.assertEqual(len(rows), 98)
        mismatches = [
            (today.isoformat(), phrase, expected.isoformat(), None if got is None else got.isoformat())
            for today, phrase, expected in rows
            for got in [resolve_phrase(phrase, today)]
            if got != expected
        ]
        self.assertEqual(mismatches, [])
        self.assertEqual(resolve_phrase('下周五', date(2026, 12, 21)).isoformat(), '2027-01-01')
        self.assertEqual(resolve_phrase('本周一', date(2026, 12, 23)).isoformat(), '2026-12-21')
        self.assertEqual(resolve_phrase('下周一', date(2026, 12, 23)).isoformat(), '2026-12-28')
        self.assertEqual(resolve_phrase('下周五', date(2026, 12, 27)).isoformat(), '2027-01-01')
        wednesday = date(2026, 12, 23)
        self.assertEqual(resolve_phrase('今天', wednesday), wednesday)
        self.assertEqual(resolve_phrase('明天', wednesday).isoformat(), '2026-12-24')
        self.assertEqual(resolve_phrase('后天', wednesday).isoformat(), '2026-12-25')
        self.assertEqual(resolve_phrase('2026-12-27', wednesday).isoformat(), '2026-12-27')
        self.assertEqual(resolve_phrase('12/30', wednesday).isoformat(), '2026-12-30')

    def test_cross_year_weeks_keep_the_monday_anchor(self):
        friday = date(2027, 1, 1)
        self.assertEqual(friday.weekday(), 4)
        self.assertEqual(resolve_phrase('本周一', friday).isoformat(), '2026-12-28')
        self.assertEqual(resolve_phrase('本周五', friday).isoformat(), '2027-01-01')
        self.assertEqual(resolve_phrase('下周一', friday).isoformat(), '2027-01-04')
        self.assertEqual(resolve_phrase('下周五', friday).isoformat(), '2027-01-08')
        self.assertEqual(resolve_phrase('本周天', date(2026, 12, 23)).isoformat(), '2026-12-27')
        self.assertEqual(resolve_phrase('下周天', date(2026, 12, 27)).isoformat(), '2027-01-03')
        self._read_back(datetime(2027, 1, 1, 9, 0, tzinfo=SHANGHAI), '本周一', '2026-12-28')
        self._read_back(datetime(2026, 12, 27, 9, 0, tzinfo=SHANGHAI), '下周五', '2027-01-01')

    def test_writeback_answer_and_evidence_match_all_ninety_eight(self):
        mismatches = []
        for today, phrase, expected in phrases(DEMO_NOW):
            stored, known, proof = self._write(datetime(
                today.year, today.month, today.day, 9, 0, tzinfo=SHANGHAI,
            ), phrase)
            iso = expected.isoformat()
            if stored != iso or iso not in (known or '') or iso not in proof:
                mismatches.append((today.isoformat(), phrase, iso, stored, iso in (known or ''), iso in proof))
        self.assertEqual(mismatches, [])

    def _read_back(self, moment, phrase, expected):
        stored, known, proof = self._write(moment, phrase)
        self.assertEqual(stored, expected)
        self.assertIn(expected, known)
        self.assertIn(expected, proof)

    def _write(self, moment, phrase):
        service = Service(':memory:', now=lambda moment=moment: moment)
        try:
            token = service.login('zhou')['token']
            service.writeback(token, 'g6', 1, {
                'node_id': 'g6-sample', 'node_status': 'partial', 'due_phrase': phrase,
            })
            node = next(item for item in service.project(token, 'g6')['nodes'] if item['id'] == 'g6-sample')
            answer = service.ask(token, PRODUCT + ' 最新进度')['items'][0]
            proof = service.evidence(token, answer['evidence_url'].rsplit('/', 1)[-1])['quote']
            return node['due_on'], answer['known'], proof
        finally:
            service.close()
