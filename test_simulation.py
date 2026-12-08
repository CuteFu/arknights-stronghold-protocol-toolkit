"""Offline mode regression tests. No window, input worker or model required."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import cv2
import numpy as np

import server
from acceptance import campaign, report
from battle import Battle
from deepseek_test import select_simulation
from experience import read_runs
from input_session import run_input
from opening import difficulty_selected, observe_opening, roster_cards, select_difficulty
from planning import opportunities
from recognition import ROOT, Observer, adjusted
from round_ledger import RoundLedger
from routes import MAPS, boss_health, enemy_pool, round_routes
from scanning import centers
from simulation import SPEED, Simulation
from strategy import availability, catalog

LOW = Simulation('standard', 1)
HIGH = Simulation('standard', 10)
SAMPLES = ROOT.parent / 'StrongholdAssistant/src/StrongholdAssistant.Tests/TestData'


class SimulationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)

    def test_settings_and_resume(self):
        for args in [('speed', 1), ('standard', None), ('standard', 0), ('standard', 11),
                     ('standard', True), ('multi', 1)]:
            with self.assertRaises(ValueError):
                Simulation(*args)
        self.assertEqual(select_simulation(None, None, None), SPEED)
        old, new = self.folder/'old.jsonl', self.folder/'new.jsonl'
        old.write_text('{"event":"settings"}', encoding='utf8')
        new.write_text(json.dumps(dict(event='settings', **HIGH.info())), encoding='utf8')
        self.assertEqual(select_simulation(None, None, old), SPEED)
        self.assertEqual(select_simulation(None, None, new), HIGH)
        with self.assertRaisesRegex(ValueError, 'resume_simulation_mismatch'):
            select_simulation('standard', 1, new)
        with self.assertRaisesRegex(ValueError, 'same_mode_and_level'):
            campaign([old, new])

    def test_switch_in_existing_session(self):
        session = Battle(window=Mock(), observer=Mock(), journal=self.folder/'journal')
        session.strategy = {'name': 'old'}
        session.requests['old-request'] = ((), {})
        session.scanner.cache['test'] = 1
        with patch.object(server, 'session', session):
            try:
                server.configure_simulation('standard', 10)
                self.assertEqual(server.strategy_catalog()['mode_id'], HIGH.id)
                self.assertEqual(server.input_session.simulation, HIGH)
                self.assertEqual(session.scanner.simulation, HIGH)
                self.assertFalse(session.scanner.cache)
                self.assertIsNone(session.strategy)
                self.assertFalse(session.requests)
                self.assertIn('old-request', session.previous_ids)
                self.assertEqual(session.rev, 1)
            finally:
                server.configure_simulation('speed')
            self.assertEqual(session.observer.simulation, SPEED)
            self.assertEqual(session.rev, 2)
            session.window.capture.assert_not_called()

    def test_history_separation(self):
        path = self.folder/'ledger'
        runs = {}
        for sim in (SPEED, LOW, HIGH):
            ledger = RoundLedger(path, [10, 12], sim)
            self.assertFalse(ledger.events)
            ledger.record('decision_snapshot', round=1)
            ledger.record('settlement', outcome='completed', rounds_cleared=sim.leader)
            runs[sim] = ledger.run
        rows = [json.loads(line) for line in path.read_text(encoding='utf8').splitlines()]
        for row in rows[:2]:
            row.pop('mode_id')
        path.write_text('\n'.join(map(json.dumps, rows)), encoding='utf8')
        for sim in runs:
            self.assertEqual(list(read_runs(path, 'next', sim.id)), [runs[sim]])

    def test_leader_camera_and_income(self):
        def bench(sim, n):
            return next(centers('bench', n, sim))[1]

        def forecast(sim, n):
            return opportunities(dict(sim.info(), round=n, board={'tracked_reserves': {}, 'placements': []},
                                      shop=[], funds=4, shop_level=1, upgrade_cost=5))
        self.assertNotEqual(bench(SPEED, 9), bench(LOW, 9))
        self.assertEqual(bench(SPEED, 9), bench(LOW, 14))
        self.assertEqual(bench(SPEED, 9), bench(HIGH, 15))
        self.assertEqual(forecast(SPEED, 1)['future_income'], [7, 8, 9])
        self.assertEqual(forecast(LOW, 1)['future_income'], [5, 6, 7])
        self.assertEqual(forecast(LOW, 1)['upgrade_shortfall'], 1)
        self.assertFalse(forecast(SPEED, 9)['future_income'])
        self.assertTrue(forecast(HIGH, 14)['optional_core'])
        self.assertFalse(forecast(LOW, 14)['optional_core'])

    def test_catalog_and_routes(self):
        self.assertLess(len(catalog()), len(catalog(simulation=LOW)))
        self.assertIn('阿戈尔', availability({}, None, LOW)['disabled'])
        self.assertNotIn('阿戈尔', availability({}, None, HIGH)['disabled'])
        self.assertFalse(Simulation('standard', 4).core)
        self.assertTrue(Simulation('standard', 5).core)
        self.assertGreater(len(enemy_pool(Simulation('standard', 9), 8)),
                           len(enemy_pool(Simulation('standard', 8), 8)))
        self.assertEqual(round_routes('m01', 15, None, LOW)['status'], 'unsupported_map_or_round')
        for level in range(1, 11):
            sim = Simulation('standard', level)
            for field in set(MAPS.values()):
                for n in range(1, sim.maximum+1):
                    data = round_routes(field, n, None, sim)
                    if sim.is_leader(n):
                        boss = data['candidates'][0]['boss_id']
                        self.assertGreater(boss_health(boss, sim, n), 0)
                        data = round_routes(field, n, boss, sim)
                    self.assertEqual(data['status'], 'catalog', (field, level, n))
                    self.assertEqual(data['mode'], sim.id)

    def test_round_report(self):
        path = self.folder/'run.jsonl'
        rows = [dict(event='settings', **HIGH.info())]
        rows.extend(dict(event='combat_seen', round=n, seconds=n+5) for n in (9, 14, 15))
        path.write_text('\n'.join(map(json.dumps, rows)), encoding='utf8')
        result = report(path)
        self.assertEqual((result['leader_seconds'], result['core_seconds']), (19, 20))

    def test_difficulty_verification_and_worker(self):
        frame = np.zeros((1080, 1920, 3), np.uint8)
        observer = Mock(simulation=LOW)
        observer.read.return_value = ['规程等级10']
        self.assertFalse(difficulty_selected(frame, observer))
        window = Mock()
        window.capture.return_value = frame
        msg = dict(op='opening', phase='difficulty', action='begin', **LOW.info())
        with patch('input_session.worker_observer', return_value=observer), patch(
                'input_session.opening_phase', return_value='difficulty'):
            result = run_input(msg, Mock(), window, {})
            self.assertEqual(result['error'], 'difficulty_unverified')
            window.click.assert_not_called()
            observer.read.return_value = ['规程等级1']
            self.assertEqual(run_input(msg, Mock(), window, {})['status'], 'ok')
            window.click.assert_called_once()

    def test_hidden_round_and_level_bounds(self):
        frame = np.zeros((1080, 1920, 3), np.uint8)
        observer = Observer.__new__(Observer)
        for simulation, text, expected in ((SPEED, '14', None), (LOW, '14', 14),
                                           (LOW, '??', None), (HIGH, '??', 15), (HIGH, '16', None)):
            observer.simulation = simulation
            observer.read = Mock(return_value=[text])
            self.assertEqual(observer.round_number(frame, True), expected)

    def test_level_scroll_select_and_recheck(self):
        current = Mock(simulation=HIGH, previous_ids=set())
        current.window.capture.return_value = np.zeros((1080, 1920, 3), np.uint8)
        with patch('opening.opening_phase', return_value='difficulty'), patch(
                'opening.difficulty_selected', side_effect=[False, False, True]), patch(
                'opening.difficulty_rows', side_effect=[{LOW.label: (1, 2)}, {HIGH.label: (1, 2)}]), patch('time.sleep'):
            self.assertEqual(select_difficulty(current, 'id')['status'], 'selected')
        sent = [c.args[0] for c in current.input_session.request.call_args_list]
        self.assertEqual([m['action'] for m in sent], ['scroll_levels', 'choose_level'])
        self.assertEqual(sent[0]['value'], 1)


@unittest.skipUnless((SAMPLES/'solo-opening-level1-1920x1080.png').exists(), 'optional local game captures')
class OfflineCaptures(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.observer = Observer(LOW)

    def frame(self, name):
        if not (SAMPLES/name).exists():
            self.skipTest('missing optional capture')
        return adjusted(cv2.imread(str(SAMPLES/name)))

    def test_intel_and_wrong_level(self):
        page = observe_opening(self.frame('solo-opening-level1-1920x1080.png'), self.observer)
        self.assertEqual(page['phase'], 'intel')
        self.assertEqual(sum(bool(v) for p in page['intel']['pools'].values() for v in p), 8)
        self.assertFalse(self.observer.mode_matches(self.frame('solo-opening-level16-1920x1080.png')))

    def test_roster(self):
        frame = self.frame('custom-picks-solo-selecting-2v2.png')
        page = observe_opening(frame, self.observer)
        self.assertEqual(page['phase'], 'roster')
        self.assertEqual(page['selected_vi'], ['2/2'])
        self.assertEqual([c['slot'] for c in roster_cards(frame, self.observer) if c['disabled']], [5, 7])

    def test_rest_and_unknown_layout(self):
        frame = self.frame('shop-ui100-2000x1125.png')
        with tempfile.TemporaryDirectory() as folder, patch(
                'battle.win32process.GetWindowThreadProcessId', return_value=(0, 2)):
            window = Mock(hwnd=1)
            window.capture.return_value = frame
            b = Battle(window=window, observer=self.observer, simulation=LOW, journal=Path(folder)/'journal')
            state = b.observe()
            self.assertEqual([state[k] for k in ('round', 'funds', 'remaining', 'shop_level', 'upgrade_cost')],
                             [1, 4, 8, 1, 5])
            self.assertEqual(len(state['shop']), 4)
            window.capture.return_value = self.frame('shop-terminal-ui100-2000x1125.png')
            self.assertEqual(b.observe()['available_actions'], [])


if __name__ == '__main__':
    unittest.main()
