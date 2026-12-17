"""
Offline tests for the page parser.

Run from the repo folder:
    python -m unittest discover -s tests -v

The snapshot test needs a saved window snapshot (JSON). Point to it with the
COSTCO_SNAPSHOT environment variable, or leave it in
~/Downloads/queue_fixtures/costco_queue_snapshot.json. Snapshots contain page
text, so keep them out of the repository.
"""
import importlib.util
import json
import os
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location('qm', ROOT / 'queue_monitor.pyw')
qm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(qm)

SNAPSHOT = Path(os.environ.get('COSTCO_SNAPSHOT',
                               Path.home() / 'Downloads' / 'queue_fixtures' / 'costco_queue_snapshot.json'))


class PickTimer(unittest.TestCase):
    def test_single_phrase(self):
        self.assertEqual(qm.pick_timer('Queue x more than an hour'), 'more than an hour')

    def test_hour_wording_wins_over_minutes(self):
        self.assertEqual(qm.pick_timer('10 minutes ago more than an hour'), 'more than an hour')

    def test_nothing_found(self):
        self.assertEqual(qm.pick_timer('nothing here'), 'Not found')


class ParsePage(unittest.TestCase):
    def test_progress_bar_value_and_time_by_id(self):
        records = [
            {'control': 'ProgressBar', 'automation_id': 'MainPart_divProgressbar', 'text': 'Progress bar', 'progress': 46.0},
            {'control': 'Text', 'automation_id': 'MainPart_lbWhichIsIn', 'text': 'more than an hour', 'progress': None},
        ]
        r = qm.parse_page('Costco - Google Chrome', records)
        self.assertEqual(r['pct'], 46.0)
        self.assertEqual(r['timer'], 'more than an hour')
        self.assertEqual(r['title'], 'Costco - Google Chrome')

    def test_queue_id_found_in_text(self):
        records = [{'control': 'Text', 'automation_id': None,
                    'text': 'Your ticket Q-AB12-34', 'progress': None}]
        self.assertEqual(parse_ids(records), ['Q-AB12-34'])

    def test_devtools_text_is_ignored(self):
        records = [{'control': 'TreeItem', 'automation_id': None,
                    'text': '<div id="x">more than an hour</div>', 'progress': None}]
        r = qm.parse_page('t', records)
        self.assertNotIn('<div', r['body'])
        self.assertEqual(r['timer'], 'Not found')


class EventEnded(unittest.TestCase):
    def test_ended_text_is_detected(self):
        records = [{'control': 'Text', 'automation_id': 'lbHeaderH2',
                    'text': 'The event has ended', 'progress': None}]
        self.assertTrue(qm.parse_page('Costco - Google Chrome', records)['ended'])

    def test_normal_page_not_ended(self):
        records = [{'control': 'Text', 'automation_id': None, 'text': 'Queue is open', 'progress': None}]
        self.assertFalse(qm.parse_page('Costco - Google Chrome', records)['ended'])


def parse_ids(records):
    return qm.parse_page('t', records)['ids']


@unittest.skipUnless(SNAPSHOT.exists(), f'no snapshot at {SNAPSHOT}')
class SnapshotReplay(unittest.TestCase):
    def test_snapshot_parses(self):
        data = json.loads(SNAPSHOT.read_text(encoding='utf-8'))
        records = [{'control': n.get('control'), 'automation_id': n.get('automation_id'),
                    'text': n.get('text') or n.get('name') or '',
                    'progress': n.get('range_value') if n.get('control') == 'ProgressBar' else None}
                   for n in data['nodes']]
        r = qm.parse_page(data['window_title'], records)
        print('\nsnapshot ->', {k: v for k, v in r.items() if k != 'body'})
        self.assertIsNotNone(r['pct'], 'progress bar value was not read from the snapshot')


if __name__ == '__main__':
    unittest.main()
