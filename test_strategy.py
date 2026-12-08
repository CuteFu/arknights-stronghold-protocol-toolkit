"""Offline checks. Uses the synced season data, with no game or input worker."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np

from battle import Battle
from recognition import ROOT
from routes import assistant_data
from strategy import availability, catalog, lookup, portrait_features, verified_card


class SimulatedList:
    hwnd = 1
    templates = dict(np.load(ROOT / 'assets' / 'anchors.npz'))

    def __init__(self, cards, locked=None):
        self.cards = cards
        self.locked = locked
        self.page = 1
        self.selected = self.confirmed = None

    def capture(self):
        frame = np.zeros((1080, 1920, 3), np.uint8)
        if self.confirmed:
            frame[31:88, 820:1156] = self.templates['opening_roster']
            return frame
        frame[35:86, 821:1074] = self.templates['opening_strategy']
        first, bar = (680, 1434) if self.selected else (1076, 1830)
        offset = (167, 425, 688)[self.page]
        frame[offset:offset+355, bar-6:bar+6] = 180
        if self.selected and self.selected != self.locked:
            frame[950:1029, 1489:1837] = self.templates['opening_strategy_detail']
        if self.page:
            start = 16 + 8*(self.page-1)
            for i, card in enumerate(self.cards[start:start+8]):
                x, y = first+i%4*210, 381+i//4*210
                cv2.rectangle(frame, (x-94, y-94), (x+94, y+94), (58, 58, 58), 4)
                icon = np.full((32, 32), 70, np.uint8)
                icon[portrait_features()[0]] = assistant_data('strategy_portraits')[card['id']]
                frame[y-85:y+85, x-85:x+85] = cv2.resize(icon, (170, 170))[:, :, None]
        return frame

    def read(self, image, **kwargs):
        return [self.selected] if self.selected else []

    def request(self, msg):
        cmd = msg['action']
        if cmd == 'wheel':
            self.page = min(2, self.page+1) if msg['value'] < 0 else 0
        elif cmd == 'scroll_to':
            self.page = round(msg['value']/500)
        elif cmd == 'strategy_card':
            index = round((msg['value']-(381 if self.page else 370))/210)*4 + msg['column']
            if self.page:
                index += 16 + (self.page-1)*8
            self.selected = self.cards[index]['initiator']
        elif cmd == 'confirm_strategy':
            assert self.selected and self.selected != self.locked
            self.confirmed = self.selected
        else:
            raise AssertionError(cmd)


class SelectionTest(unittest.TestCase):
    def setUp(self):
        self.cards = catalog()
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.journal = Path(temp.name) / 'test.jsonl'

    def test_context(self):
        intel = {'pools': {'left': ['炎'], 'right': ['萨尔贡']}, 'incomplete': ['调和']}
        left = catalog(availability(intel, 'left'))
        self.assertEqual(lookup(left, '佩佩')['suitability'], 'restricted')
        self.assertEqual(lookup(left, 'Pith')['suitability'], 'partial')
        self.assertEqual(lookup(left, '杜遥夜')['suitability'], 'available')
        self.assertIsNone(verified_card(left, ['阿米娅', '博学多通']))

    @patch('time.sleep', return_value=None)
    def test_all_cards(self, _sleep):
        self.assertEqual(len(self.cards), 31)
        for card in self.cards:
            with self.subTest(card=card['name']):
                sim = SimulatedList(self.cards)
                battle = Battle(sim, sim, self.journal, sim)
                result = battle.select_strategy(card['name'], [], card['id'])
                self.assertEqual(result['status'], 'confirmed')
                self.assertEqual(sim.confirmed, card['initiator'])
                self.assertEqual(battle.strategy['id'], card['id'])

    @patch('time.sleep', return_value=None)
    def test_unavailable_and_repeat(self, _sleep):
        sim = SimulatedList(self.cards, locked='佩佩')
        battle = Battle(sim, sim, self.journal, sim)
        result = battle.select_strategy('佩佩', ['陈'], 'test')
        self.assertEqual(result['status'], 'confirmed')
        self.assertEqual(sim.confirmed, '陈')
        self.assertEqual(battle.select_strategy('陈', [], 'test')['status'], 'opening_request_id_required_or_used')


if __name__ == '__main__':
    unittest.main()
