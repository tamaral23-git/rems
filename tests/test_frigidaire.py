import unittest
from types import SimpleNamespace
from rems.adapters.frigidaire import extract_telemetry

class FrigidaireTests(unittest.TestCase):
    def test_extract(self):
        metrics, states = extract_telemetry(SimpleNamespace(reported={
            'sensorHumidity': 56, 'targetHumidity': 55, 'ambientTemperatureC': 28,
            'applianceState': 'running', 'mode': 'dry', 'fanSpeedSetting': 'low',
            'waterTankFull': 'NO', 'filterState': 'good'}))
        self.assertIn(('internal_humidity_pct', 56.0, '%'), metrics)
        self.assertIn(('target_humidity_pct', 55.0, '%'), metrics)
        self.assertEqual(states['applianceState'], 'running')
    def test_invalid_numeric(self):
        metrics, _ = extract_telemetry(SimpleNamespace(reported={'sensorHumidity': True, 'targetHumidity': float('nan')}))
        self.assertEqual(metrics, [])

if __name__ == '__main__': unittest.main()
