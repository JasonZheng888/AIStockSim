"""Old account protection; synthetic data only, inside project build files."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import StockTradingSim as sim


class AccountMigrationTests(unittest.TestCase):
    def setUp(self):
        root = Path(__file__).resolve().parents[1] / 'build' / 'account-migration-tests'
        root.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=root)
        self.path = Path(self.temp.name) / 'portfolio.json'
        self.config = patch.object(sim, 'CONFIG_FILE', str(self.path))
        self.config_dir = patch.object(sim, 'CONFIG_DIR', str(self.path.parent))
        self.config.start()
        self.config_dir.start()

    def tearDown(self):
        self.config_dir.stop()
        self.config.stop()
        self.temp.cleanup()

    def old_account(self):
        data = sim.PortfolioStore.__new__(sim.PortfolioStore)._default()
        data.update(version='3.3.0', cash=12345.0)
        data['lots'] = [{'code': 'sh688820', 'qty': 201, 'buy_price': 25.0,
                         'actual_price': 25.0, 'breakeven_price': 24.0,
                         'buy_date': '2026-09-30', 'local_signal_id': 'third:old',
                         'structure_stop': 20.0, 'stop_triggered': True}]
        data['pending_orders'] = [{'id': 'old-order', 'code': 'sh688820', 'action': 'BUY',
                                   'qty': 201, 'limit_price': 22.0, 'status': 'ACTIVE',
                                   'local_auto_event_id': 'old-auto-event'}]
        data['strategy_settings']['local_auto_events'] = {'old-auto-event': True}
        data['strategy_settings']['local_auto_dispatches'] = ['old-auto-event']
        return data

    def write(self, data):
        self.path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
        return self.path.read_bytes()

    def test_complete_batches_and_idempotency_survive_with_immutable_backup(self):
        old = self.old_account()
        original = self.write(old)
        store = sim.PortfolioStore()
        for key in ('cash', 'lots', 'trades', 'pending_orders'):
            self.assertEqual(store.data[key], old[key])
        for key in ('local_auto_events', 'local_auto_dispatches'):
            self.assertEqual(store.data['strategy_settings'][key], old['strategy_settings'][key])
        backup = self.path.parent / 'backups' / 'pre-v4' / 'portfolio.json'
        self.assertEqual(backup.read_bytes(), original)
        store.save()
        self.assertEqual(json.loads(self.path.read_text(encoding='utf-8'))['version'], sim.APP_VERSION)
        self.assertEqual(backup.read_bytes(), original)

    def test_corrupt_or_incomplete_account_never_becomes_new_default_funds(self):
        cases = [[], {'cash': 500000}, {**self.old_account(), 'cash': float('nan')},
                 {**self.old_account(), 'lots': 'damaged'},
                 {**self.old_account(), 'pending_orders': [None]},
                 {**self.old_account(), 'pending_orders': [{'status': 'ACTIVE', 'qty': 0}]},
                 {**self.old_account(), 'lots': [{'code': 'sh688820', 'qty': 1.5}]}]
        for data in cases:
            with self.subTest(data_type=type(data).__name__):
                original = self.write(data)
                with self.assertRaisesRegex(ValueError, '保留原文件'):
                    sim.PortfolioStore()
                self.assertEqual(self.path.read_bytes(), original)
        self.path.write_text('{broken', encoding='utf-8')
        with self.assertRaises(ValueError):
            sim.PortfolioStore()
        self.assertEqual(self.path.read_text(encoding='utf-8'), '{broken')

    def test_later_3x_edits_get_another_backup_revision(self):
        old = self.old_account()
        first = self.write(old)
        sim.PortfolioStore()
        old['cash'] = 54321
        second = self.write(old)
        sim.PortfolioStore()
        folder = self.path.parent / 'backups' / 'pre-v4'
        revisions = [path.read_bytes() for path in folder.glob('portfolio-*.json')]
        self.assertCountEqual(revisions, [first, second])
        self.assertEqual((folder / 'portfolio.json').read_bytes(), first)


if __name__ == '__main__':
    unittest.main()
