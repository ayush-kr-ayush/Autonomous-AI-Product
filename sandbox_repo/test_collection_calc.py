import unittest
from collection_calc import calculate_collected_total

SAMPLE = [
    {'id': '1', 'amount': 1000, 'status': 'SETTLED'},
    {'id': '2', 'amount': 500, 'status': 'PENDING'},
    {'id': '3', 'amount': 250, 'status': 'FAILED'},
]

class TestCollectionCalc(unittest.TestCase):
    def test_only_settled_counted(self):
        self.assertEqual(calculate_collected_total(SAMPLE, include_pending=False), 1000)
