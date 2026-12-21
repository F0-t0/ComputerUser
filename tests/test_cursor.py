import unittest
from computeruser.cursor import CursorMotion


class CursorMotionTests(unittest.TestCase):
    def test_move_interpolates(self):
        c = CursorMotion()
        c.observe((0, 0), [], 'session', now=1)
        c.observe((100, 50), [{'seq': 1, 'kind': 'move', 'start': [0, 0], 'end': [100, 50], 'at': 1.1}], 'session', now=1.1)
        mid = c.sample(1.15)
        self.assertTrue(mid.moving)
        self.assertGreater(mid.position[0], 0)
        self.assertLess(mid.position[0], 100)
        self.assertEqual(c.sample(2).position, (100, 50))

    def test_click_pulses_once(self):
        c = CursorMotion()
        c.observe((10, 10), [], 'session', now=1)
        event = {'seq':1, 'kind':'click', 'start':[10,10], 'end':[10,10], 'at':1.1}
        c.observe((10, 10), [event], 'session', now=1.1)
        frame = c.sample(1.25)
        self.assertIsNotNone(frame.ripple)
        self.assertLess(frame.scale, 1)
        c.observe((10, 10), [event], 'session', now=1.26)
        c.sample(2)
        self.assertFalse(c.sample(2.1).moving)

    def test_drag_moves_and_draws_trail(self):
        c = CursorMotion()
        c.observe((30, 30), [], 'session', now=1)
        c.observe((330, 30), [{'seq':1,'kind':'drag','start':[30,30],'end':[330,30],'at':1.1}], 'session', now=1.1)
        mid = c.sample(1.28)
        self.assertEqual(mid.drag_origin, (30, 30))
        self.assertLess(mid.position[0], 330)
        self.assertEqual(c.sample(2).position, (330, 30))

    def test_new_session_and_hide_reset_events(self):
        c = CursorMotion()
        c.observe((5, 5), [], 's1', now=1)
        c.observe((100, 50), [], 's2', now=2)
        self.assertEqual(c.sample(2).position, (100, 50))
        c.observe(None, [], 's2', now=3)
        self.assertIsNone(c.sample(3).position)


if __name__ == '__main__': unittest.main()
