import importlib.util
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

VISION = importlib.util.find_spec('cv2') is not None and importlib.util.find_spec('torch') is not None


@unittest.skipUnless(VISION, 'Vision dependencies are optional for simulator-only tests')
class VisionPipelineTests(unittest.TestCase):
    def test_replay_analyses_every_sample_and_holds_the_video_when_inference_is_slow(self):
        import cv2
        import numpy as np
        from beltpulse.emulator.runner import CctvRunner
        from beltpulse.emulator.master import Master

        class SlowEngine:
            def __init__(self, *args):
                pass
            def score(self, image):
                time.sleep(.12)
                return .001, image
            def gradcam(self, window):
                return np.zeros((160, 384), np.float32)

        class ROI:
            def __init__(self, *args):
                self.last_box = None
            def crop(self, frame):
                self.last_box = [0, 0, frame.shape[1], frame.shape[0]]
                return frame

        with tempfile.TemporaryDirectory() as directory, \
                patch('beltpulse.emulator.runner.AnomalyEngine', SlowEngine), \
                patch('beltpulse.emulator.runner.BeltROI', ROI), \
                patch('beltpulse.emulator.runner.REPLAY_STEP', 2):
            video = Path(directory) / 'source.mp4'
            writer = cv2.VideoWriter(str(video), cv2.VideoWriter_fourcc(*'mp4v'), 20, (320, 180))
            self.assertTrue(writer.isOpened())
            for i in range(40):
                writer.write(np.full((180, 320, 3), i, np.uint8))
            writer.release()
            selection = {'threshold_on': .5, 'threshold_off': .25, 'debounce': {'k': 1, 'n': 1}}
            with Master('synthetic', .5, 'speed test', .25) as master:
                master.runner = CctvRunner(master, selection, None, None, None, str(video), 0, 1, None, True)
                scored, observe = [], master.observe
                master.observe = lambda meta, *a, **kw: (scored.append(meta['index']), observe(meta, *a, **kw))
                start = time.monotonic()
                master.start(.5)
                master.worker.join(20)
                elapsed = time.monotonic() - start
                self.assertFalse(master.worker.is_alive())
                self.assertEqual(master.status, 'finished', master.message)
                self.assertTrue(master.video_completed)
                # Every second frame plus the last one, although the model cannot keep up with the 4 s replay.
                self.assertEqual(scored, [*range(0, 40, 2), 39])
                self.assertGreaterEqual(elapsed, 4)
                self.assertAlmostEqual(master.playback_position(), 2.0, delta=.01)

    def test_inverse_crop_resize_and_padding_coordinates(self):
        from beltpulse.emulator.localization import map_box, regions
        import numpy as np

        # 1920x1080 frame; ROI is 1600x800, centered model crop starts at full-frame (260, 178).
        self.assertEqual(map_box([0, 0, 384, 160], (160, 384), [100, 50, 1700, 850], (1080, 1920)),
                         [260, 178, 1540, 722])
        self.assertEqual(map_box([192, 80, 222, 100], (160, 384), [100, 50, 1700, 850], (1080, 1920)),
                         [900, 450, 1000, 518])
        # Odd reflect padding must be inverted exactly, and clipped to the real ROI.
        self.assertEqual(map_box([0, 0, 384, 160], (160, 384), [20, 10, 619, 409], (500, 700)),
                         [20, 10, 619, 409])
        cam = np.zeros((160, 384), np.float32)
        cam[50:60, 110:120], cam[90:100, 240:250] = 1, 1
        frame = np.zeros((720, 1280, 3), np.uint8)
        boxes = regions(cam, frame, [0, 0, 1280, 720], .9)
        self.assertEqual(len(boxes), 2)
        self.assertEqual(boxes[0]['bbox'], [366, 258, 400, 292])
        # A hot spot entirely in reflected padding must not become an object.
        cam[:] = 0
        cam[1:5, 1:5] = 1
        self.assertEqual(regions(cam, frame, [100, 100, 500, 400], .9), [])

    def test_novel_regions_are_localized_and_only_classifier_flagged_ones_are_kept(self):
        import numpy as np
        from beltpulse.emulator.foreground import CleanBeltModel, verified_objects
        from beltpulse.emulator.localization import appearance

        class Engine:
            calls = 0
            def score(self, belt):
                self.calls += 1
                return (.9 if (belt > 200).any() else .01), belt

        rng = np.random.default_rng(1)
        box = [10, 10, 330, 190]

        def belt():
            return np.clip(rng.normal(70, 4, (200, 340, 3)), 0, 255).astype(np.uint8)

        model = CleanBeltModel(min_updates=3)
        engine = Engine()
        self.assertEqual(verified_objects(model, engine, belt(), box, .5, appearance), [])
        for _ in range(3):
            model.learn(belt(), box)
        frame = belt()
        frame[60:110, 80:200] = 230           # a flagged object
        frame[130:170, 250:310] = (60, 190, 70)  # novel colour, but the classifier does not flag it
        found = verified_objects(model, engine, frame, box, .5, appearance)
        self.assertEqual(len(found), 1)
        x1, y1, x2, y2 = found[0]['bbox']
        self.assertTrue(abs(x1 - 80) <= 8 and abs(x2 - 200) <= 8 and abs(y1 - 60) <= 8 and abs(y2 - 110) <= 8,
                        found[0]['bbox'])
        self.assertEqual(found[0]['source'], 'verified_object')
        before = engine.calls
        again = verified_objects(model, engine, frame, box, .5, appearance, known=[(found[0]['bbox'], .97)])
        self.assertEqual((len(again), again[0]['score']), (1, .97))
        self.assertEqual(engine.calls - before, 1)  # only the unrelated candidate is verified again

    def test_roi_loss_does_not_reuse_stale_crop(self):
        from conveyorguard.inference import BeltROI
        import numpy as np

        roi = object.__new__(BeltROI)
        roi.last_box = [10, 10, 20, 20]
        class NoBoxes:
            boxes = []
        class EmptyModel:
            def predict(self, *args, **kwargs):
                return [NoBoxes()]
        roi.model = EmptyModel()
        frame = np.zeros((100, 200, 3), np.uint8)
        self.assertIs(roi.crop(frame), frame)
        self.assertIsNone(roi.last_box)

    def test_mp4_single_sequential_simultaneous_and_occluded_regions(self):
        import cv2
        import numpy as np
        from PIL import Image
        from conveyorguard.inference import center_window
        from beltpulse.emulator.runner import CctvRunner
        from beltpulse.emulator.master import Master

        class SyntheticEngine:
            def __init__(self, *args):
                pass
            def score(self, image):
                window = np.array(center_window(Image.fromarray(cv2.cvtColor(image, cv2.COLOR_BGR2RGB))))
                mask = self.gradcam(window)
                return (.9 if mask.any() else .001), window
            def gradcam(self, window):
                return ((window[:, :, 0] > 150) & (window[:, :, 1] < 80)).astype(np.float32)

        class SyntheticROI:
            def __init__(self, *args):
                self.last_box = None
            def crop(self, frame):
                self.last_box = [0, 0, 1280, 720]
                return frame

        def single(i):
            return [(100 + 4 * i, 220, 60, 40)] if 1 <= i <= 12 else []
        def sequential(i):
            return single(i) if i < 30 else [(200 + 4 * (i - 30), 220, 60, 40)] if i <= 42 else []
        def simultaneous(i):
            return [(100 + 4 * i, 220, 60, 40), (700 - 5 * i, 420, 110, 30)] if 1 <= i <= 40 else []
        def occluded(i):
            return simultaneous(i) if i not in (15, 16, 17) else []

        selection = {'threshold_on': .5, 'threshold_off': .25, 'debounce': {'k': 3, 'n': 5}}
        with tempfile.TemporaryDirectory() as directory, \
                patch('beltpulse.emulator.runner.AnomalyEngine', SyntheticEngine), \
                patch('beltpulse.emulator.runner.BeltROI', SyntheticROI):
            for name, scenario, count in (('single', single, 1), ('sequential', sequential, 2),
                                           ('simultaneous', simultaneous, 2), ('occluded', occluded, 2),
                                           ('evidence_failure', simultaneous, 2), ('limited', single, 1)):
                with self.subTest(scenario=name):
                    video = Path(directory) / f'{name}.mp4'
                    writer = cv2.VideoWriter(str(video), cv2.VideoWriter_fourcc(*'mp4v'), 25, (1280, 720))
                    self.assertTrue(writer.isOpened())
                    try:
                        for i in range(56):
                            image = np.zeros((720, 1280, 3), np.uint8)
                            for x, y, w, h in scenario(i):
                                cv2.rectangle(image, (x, y), (x + w, y + h), (0, 0, 255), -1)
                            writer.write(image)
                    finally:
                        writer.release()
                    with Master('synthetic', .5, name, .25, evidence_dir=Path(directory) / 'evidence') as master:
                        if name == 'evidence_failure':
                            attach = master.attach_evidence
                            def fail_first(event, files):
                                if event['anomaly_id'] == 'ANM-001':
                                    raise OSError('Simulated disk failure')
                                attach(event, files)
                            master.attach_evidence = fail_first
                        limit = 8 if name == 'limited' else None
                        master.runner = CctvRunner(master, selection, None, None, None, str(video), 0, 1, limit, True,
                                                   realtime=False)
                        with patch('beltpulse.emulator.runner.LOG.exception') as log:
                            master.start()
                            master.worker.join(20)
                            if name == 'evidence_failure':
                                log.assert_called_once()
                            else:
                                log.assert_not_called()
                        self.assertFalse(master.worker.is_alive())
                        self.assertEqual(master.status, 'finished', master.message)
                        self.assertEqual(master.frames_scored, limit or 56)
                        self.assertEqual(master.frame['index'], (limit or 56) - 1)
                        self.assertEqual(master.video_completed, limit is None)
                        self.assertEqual(master.frames_decoded, limit or 56)
                        if limit:
                            self.assertIn('before EOF', master.message)
                        state = master.snapshot()
                        self.assertEqual(state['anomaly_count'], count)
                        # Unresolved anomalies stay on the belt strip, but no camera box once the replay is over.
                        self.assertEqual(len(state['tracks']), count)
                        self.assertTrue(all(t['bbox'] is None for t in state['tracks']))
                        self.assertEqual(len(master.events), count)
                        self.assertEqual(len({e['tracking_id'] for e in master.events}), count)
                        for event in master.events:
                            if name == 'evidence_failure' and event['anomaly_id'] == 'ANM-001':
                                self.assertEqual(event['evidence'], [])
                                self.assertIn('disk failure', event['evidence_error'])
                                continue
                            self.assertEqual(event['evidence'], ['snapshot', 'gradcam', 'crop'])
                            self.assertAlmostEqual(event['frame_s'], event['frame'] / 25)
                            frame_number = event['frame']
                            # Region bounds must enclose their own synthetic object, not both objects.
                            box = event['initial_bbox']
                            original = min(scenario(frame_number), key=lambda r: abs(r[0] - box[0]))
                            self.assertLessEqual(abs(box[0] - original[0]), 5)
                            self.assertLessEqual(abs(box[1] - original[1]), 5)
                            crop = cv2.imdecode(np.frombuffer(master.evidence_image(event['key'], 'crop'), np.uint8), 1)
                            self.assertEqual(list(crop.shape[:2]), [box[3] - box[1], box[2] - box[0]])
                            saved = json.loads((master.evidence_dir / f"{event['key']}.json").read_text())
                            self.assertEqual(saved['frame'], frame_number)
                            self.assertGreater(len(event['history']), 1)
