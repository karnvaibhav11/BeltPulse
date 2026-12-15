import unittest

from beltpulse.emulator.tracking import MultiObjectTracker


def detection(x, y=100, width=30, height=20, score=.9):
    return {'bbox': [x, y, x + width, y + height], 'score': score}


class TrackingTests(unittest.TestCase):
    def test_simultaneous_and_sequential_regions_confirm_once_without_score_reset(self):
        tracker = MultiObjectTracker(k=3, n=5)
        seen = set()
        for frame in range(60):
            boxes = [detection(10 + frame * 2), detection(500 - frame * 2, 200)] if frame < 20 else []
            if frame >= 40:
                boxes = [detection(100 + frame * 2)]
            tracks = tracker.update(boxes, frame, frame / 25)
            seen.update(t['tracking_id'] for t in tracks)
            if frame == 10:
                self.assertEqual(len([t for t in tracks if t['observed']]), 2)
            if frame == 39:
                self.assertFalse(any(t['observed'] for t in tracks))
        self.assertEqual(seen, {1, 2, 3})

    def test_prediction_preserves_ids_through_crossing_and_temporary_occlusion(self):
        tracker = MultiObjectTracker(k=1, n=1)
        for frame in range(10):
            tracks = tracker.update([detection(frame * 5), detection(150 - frame * 5)], frame, frame / 25)
        tracks = tracker.update([], 10, .4)
        self.assertTrue(all(t['tracking_status'] == 'occluded' and not t['observed'] for t in tracks))
        # A merged attention component is ambiguous: keep both IDs, draw neither, create no third event.
        tracks = tracker.update([detection(45, width=100)], 11, .44)
        self.assertEqual({t['tracking_id'] for t in tracks}, {1, 2})
        self.assertFalse(any(t['observed'] for t in tracks))
        for frame in range(12, 26):
            tracks = tracker.update([detection(150 - frame * 5), detection(frame * 5)], frame, frame / 25)
        by_id = {t['tracking_id']: t for t in tracks}
        self.assertEqual(set(by_id), {1, 2})
        self.assertGreater(by_id[1]['bbox'][0], by_id[2]['bbox'][0])

    def test_stale_track_expires_and_new_entry_gets_new_id(self):
        tracker = MultiObjectTracker(k=1, n=1)
        self.assertEqual(tracker.update([detection(0)], 0, 0)[0]['tracking_id'], 1)
        tracks = tracker.update([], 20, .8)
        self.assertEqual(tracks[0]['tracking_status'], 'left')
        self.assertFalse(tracks[0]['observed'])
        self.assertEqual(tracker.update([detection(0)], 21, .84)[0]['tracking_id'], 2)

    def test_transient_and_below_threshold_regions_do_not_register(self):
        tracker = MultiObjectTracker(k=3, n=5, threshold=.5)
        self.assertEqual(tracker.update([detection(0, score=.3)], 0, 0), [])
        self.assertEqual(tracker.update([detection(0)], 1, .04), [])
        for i in range(2, 20):
            self.assertEqual(tracker.update([], i, i / 25), [])

    def test_marginal_scores_never_confirm_but_a_strong_score_records_when_the_object_first_appeared(self):
        tracker = MultiObjectTracker(k=3, n=5, min_peak=.5)
        for frame in range(6):
            self.assertEqual(tracker.update([detection(10 + frame * 4, score=.02)], frame, frame / 10), [])
        tracker = MultiObjectTracker(k=3, n=5, min_peak=.5)
        for frame in range(5):
            tracks = tracker.update([detection(10 + frame * 4, score=.02 if frame < 2 else .9)], frame, frame / 10)
        self.assertEqual([(t['first_frame'], t['first_seconds'], t['peak']) for t in tracks], [(0, 0, .9)])

    def test_verified_hits_count_more_and_a_growing_object_keeps_its_id(self):
        tracker = MultiObjectTracker(k=3, n=5, min_peak=.5, verified_weight=1.5)
        tracks = []
        # An object entering the frame: the box grows nearly 7-fold between two samples but still contains the old one.
        for frame, box in enumerate(([1100, 320, 1280, 360], [800, 280, 1280, 380])):
            tracks = tracker.update([{'bbox': box, 'score': .95, 'source': 'verified_object'}], frame, frame / 5)
        self.assertEqual([(t['tracking_id'], t['confirmed']) for t in tracks], [(1, True)])
        slow = MultiObjectTracker(k=3, n=5, min_peak=.5, verified_weight=1.5)
        for frame in range(2):
            tracks = slow.update([{'bbox': [10 + frame, 10, 40, 40], 'score': .95}], frame, frame / 5)
        self.assertEqual(tracks, [])  # attention regions still need three hits

