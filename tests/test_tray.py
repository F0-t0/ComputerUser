"""Pure tray helpers: no graphical session or Qt dependency needed."""
import unittest
from computeruser.tray import _pixel_at, _status_label


class TrayHelpersTests(unittest.TestCase):
    def test_letterbox_mapping(self):
        rect = (100., 50., 640., 400.)
        size = (1280, 800)
        self.assertEqual(_pixel_at(rect, (100, 50), size), (0, 0))
        self.assertEqual(_pixel_at(rect, (420, 250), size), (640, 400))
        self.assertEqual(_pixel_at(rect, (739.999, 449.999), size), (1279, 799))
        self.assertIsNone(_pixel_at(rect, (740., 450.), size))
        self.assertIsNone(_pixel_at(rect, (99., 100.), size))
        self.assertIsNone(_pixel_at(rect, (200., 40.), size))
        self.assertIsNone(_pixel_at((0, 0, 0, 0), (0, 0), size))

    def test_state_labels(self):
        self.assertEqual(_status_label({}), 'Service offline')
        self.assertEqual(_status_label({'state': 'takeover', 'agent_enabled': True}), 'Human takeover')
        self.assertIn('access granted', _status_label({'state': 'paused', 'agent_enabled': True}))
        self.assertEqual(_status_label({'state': 'stopped'}), 'Workspace stopped')


if __name__ == '__main__':
    unittest.main()
