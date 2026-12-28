import json
import threading
import time
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from beltpulse.emulator.master import Master
from beltpulse.emulator.master_web import create_server

TIMING = {'roi_ms': 18.0, 'infer_ms': 22.0, 'decide_ms': 0.1, 'frame_ms': 45.0}
ROI = [6, 60, 1280, 669]


class MasterTests(unittest.TestCase):
    def setUp(self):
        self.master = Master('convnext_tiny', 0.0164, 'RECORDED CCTV', 0.0098)
        self.addCleanup(self.master.close)

    def frame(self, active, index=2400):
        return {'index': index, 'seconds': index / 117.8, 'score': 0.2 if active else 0.001, 'active': active,
                'fps': 12.0, 'size': [1280, 720], 'roi': ROI}

    def test_raised_alarm_reaches_plc_and_scada_with_position(self):
        self.master.observe(self.frame(False), b'jpeg')  # heartbeat makes the AI healthy at the PLC
        event = self.master.publish_alarm(1, 0.2, time.monotonic_ns(), TIMING)
        self.assertEqual(event['receipt']['status'], 'ACCEPTED')
        self.assertEqual(event['scada']['mask'], 1)
        self.assertTrue(any(x['fc'] == 16 and x['words'][3] == 200 and x['words'][4] == self.master.camera
                            for x in event['trace'] if x['direction'] == 'TX'))
        self.assertTrue(any(x['channel'] == 'SCADA reader' and x['fc'] == 3 for x in event['trace']))
        self.assertEqual(len(event['stages']), 6)
        # Object on the right of the frame is upstream of the camera when material flows right-to-left.
        self.master.observe(self.frame(True, 2401), b'jpeg', [1000, 300, 1100, 400],
                            {1: {'snapshot': b'snap', 'gradcam': None, 'crop': b'crop'}})
        state = self.master.snapshot()
        cam = self.master.site.camera['chainage_m']
        self.assertLess(state['latest']['position']['chainage_m'], cam)
        self.assertEqual(state['track']['state'], 'IN CAMERA VIEW')
        self.assertEqual(state['latest']['evidence'], ['snapshot', 'crop'])
        self.assertEqual(state['registers']['rows'][2]['value'], 1)  # anomaly code FOREIGN_MATERIAL
        self.master.track.lost()
        time.sleep(0.05)
        moved = self.master.snapshot()['track']
        self.assertEqual(moved['state'], 'ESTIMATED (DEAD RECKONING)')
        self.assertGreater(moved['current_m'], state['track']['current_m'])
        ack = self.master.acknowledge_incident(event['key'])
        self.assertTrue(ack['alarms'][0]['operator_ack'])
        self.assertNotIn('timeline', self.master.report())
        self.master.runner = lambda: None
        self.master.start()
        self.master.worker.join()
        state = self.master.snapshot()
        self.assertEqual((state['scada']['mask'], state['latest'], state['alarm_ack_utc']), (0, None, None))
        self.assertEqual(state['events'], [])  # a new replay starts with a clean dashboard

    def test_operator_confirms_removal_after_ack_without_losing_evidence(self):
        self.master.observe(self.frame(False), b'jpeg')
        event = self.master.publish_alarm(1, 0.2, time.monotonic_ns(), TIMING)
        box = [1000, 300, 1100, 400]
        self.master.observe(self.frame(True), b'jpeg', box, {1: {'snapshot': b'snap'}})
        with self.assertRaisesRegex(ValueError, 'Acknowledge'):
            self.master.confirm_removal(event['key'])

        self.master.acknowledge_incident(event['key'])
        state = self.master.snapshot()
        self.assertEqual(state['scada']['mask'], 1)
        self.assertEqual(state['track']['key'], event['key'])
        self.assertIsNotNone(state['alarm_ack_utc'])

        self.master.confirm_removal(event['key'])
        # A further positive frame for the same recording must not revive the resolved track.
        self.master.observe(self.frame(True, 2401), b'jpeg', box)
        state = self.master.snapshot()
        self.assertEqual(state['scada']['mask'], 0)
        self.assertEqual(state['registers']['rows'][-2]['value'], 0)
        self.assertIsNone(state['track'])
        self.assertTrue(state['frame']['active'])
        saved = self.master.report()['events'][0]
        self.assertLessEqual(saved['utc'], saved['ack_utc'])
        self.assertLessEqual(saved['ack_utc'], saved['removed_utc'])
        self.assertEqual(saved['position'], event['position'])
        self.assertEqual(self.master.evidence[event['key']]['snapshot'], b'snap')

        new = self.master.publish_alarm(2, 0.21, time.monotonic_ns(), TIMING)
        self.master.observe(self.frame(True, 2402), b'jpeg', box)
        with self.assertRaisesRegex(ValueError, 'current alarm'):
            self.master.confirm_removal(event['key'])
        state = self.master.snapshot()
        self.assertEqual(state['incident']['key'], new['key'])
        self.assertEqual(state['track']['key'], new['key'])
        self.assertIsNone(state['alarm_ack_utc'])
        self.assertEqual(state['scada']['mask'], 1)

    def test_anomaly_ids_restart_for_each_video_run(self):
        self.master.mark_camera(True)
        ids = []
        for run in (1, 2):
            self.master.run_number = run
            for i in (1, 2):
                meta = self.frame(True, i)
                track = {'tracking_id': i, 'bbox': [100, 200, 140, 240], 'score': .9, 'frame': i,
                         'seconds': meta['seconds'], 'observed': True, 'tracking_status': 'tracking'}
                ids.append(self.master.register_anomaly({**track}, {**meta, 'video_id': 'v'}, time.monotonic_ns(),
                                                        TIMING)['anomaly_id'])
        self.assertEqual(ids, ['ANM-001', 'ANM-002', 'ANM-001', 'ANM-002'])

    def test_clear_wipes_finished_results_but_never_reuses_saved_evidence_keys(self):
        self.master.mark_camera(True)
        with tempfile.TemporaryDirectory() as directory:
            self.master.evidence_dir = Path(directory)
            meta = {**self.frame(True, 5), 'video_id': 'v'}
            track = {'tracking_id': 1, 'bbox': [100, 200, 140, 240], 'score': .9, 'frame': 5,
                     'seconds': meta['seconds'], 'observed': True, 'tracking_status': 'tracking'}
            self.master.run_number = 1
            event = self.master.register_anomaly(track, meta, time.monotonic_ns(), TIMING)
            self.master.attach_evidence(event, {'snapshot': b'one'})
            self.assertEqual(self.master.clear(), {'status': 'CLEARED'})
            state = self.master.snapshot()
            self.assertEqual((state['events'], state['anomaly_count'], state['frame'], state['scada']['mask']), ([], 0, None, 0))
            self.assertIsNone(self.master.evidence_image('1-1', 'snapshot'))
            self.assertTrue((Path(directory) / '1-1.json').exists())  # saved evidence is untouched
            self.master.run_number = 2
            second = self.master.register_anomaly(track, meta, time.monotonic_ns(), TIMING)
            self.assertEqual((second['key'], second['anomaly_id']), ('2-1', 'ANM-001'))

    def test_slowed_playback_slows_the_clock_and_belt_dead_reckoning(self):
        for speed in (0, 1.5, True, 'fast', .75, 1):
            with self.assertRaisesRegex(ValueError, 'Playback speed'):
                self.master.start(speed)
        self.master.playback_rate = .5
        self.master.begin_playback(10, 100)
        time.sleep(.4)
        self.assertAlmostEqual(self.master.playback_position(), 10.2, delta=.08)
        from beltpulse.emulator.site import Track
        track = Track(self.master.site, 'k', 600, 50, 0)
        track.lost()
        full, half = track.view(10_000_000_000), track.view(10_000_000_000, .5)
        self.assertAlmostEqual(full['current_m'] - 600, 2 * (half['current_m'] - 600), delta=.2)
        self.assertAlmostEqual(half['eta_head_s'] * .5, half['to_head_m'] / self.master.site.speed, delta=.2)

    def test_replay_clock_waits_at_its_limit_without_making_up_the_time(self):
        self.master.playback_rate = .5
        self.master.begin_playback(10, 100)
        self.master.limit_playback(10.05)
        time.sleep(.4)
        self.assertEqual(self.master.playback_position(), 10.05)
        self.master.limit_playback(20)
        time.sleep(.2)
        self.assertAlmostEqual(self.master.playback_position(), 10.15, delta=.08)

    def test_missed_healthy_heartbeat_does_not_end_the_run(self):
        gateway = self.master.runtime.gateway(self.master.belt)
        with patch.object(gateway, 'heartbeat', side_effect=TimeoutError):
            with self.assertLogs('beltpulse.emulator.master', 'WARNING'):
                self.master.observe(self.frame(False), b'jpeg')
            with self.assertRaises(TimeoutError):
                self.master.mark_camera(False)
        self.assertEqual(self.master.frames_scored, 1)

    def test_stale_alarm_is_rejected_by_gateway(self):
        self.master.observe(self.frame(False), b'jpeg')
        event = self.master.publish_alarm(1, 0.2, time.monotonic_ns() - 2_000_000_000, TIMING)
        self.assertIn('Stale', event['error'])
        self.assertIsNone(event['receipt'])
        self.assertEqual(event['scada']['mask'], 0)

    def test_independent_records_evidence_and_queue_survive_more_than_fifty_anomalies(self):
        self.master.mark_camera(True)
        events = []
        with tempfile.TemporaryDirectory() as directory:
            self.master.evidence_dir = Path(directory)
            for i in range(1, 54):
                meta = {**self.frame(True, i), 'video_id': 'video-sha256'}
                track = {'tracking_id': i, 'bbox': [100, 200, 140, 240], 'score': .9,
                         'frame': i, 'seconds': meta['seconds'], 'observed': True, 'tracking_status': 'tracking'}
                event = self.master.register_anomaly(track, meta, time.monotonic_ns(), TIMING)
                self.assertIs(event, self.master.register_anomaly(track, meta, time.monotonic_ns(), TIMING))
                self.master.attach_evidence(event, {'snapshot': f'evidence-{i}'.encode()})
                self.master.observe(meta, b'jpeg', tracks=[track])
                events.append(event)
                self.master.mark_camera(True)
            state = self.master.snapshot()
            self.assertEqual(state['anomaly_count'], 53)
            self.assertEqual([e['anomaly_id'] for e in state['events']], [f'ANM-{i:03d}' for i in range(1, 54)])
            for i, event in enumerate(events, 1):
                self.assertEqual(self.master.evidence_image(event['key'], 'snapshot'), f'evidence-{i}'.encode())
                saved = json.loads((Path(directory) / f"{event['key']}.json").read_text())
                self.assertEqual((saved['tracking_id'], saved['frame'], saved['video_id']), (i, i, 'video-sha256'))
                self.assertEqual(event['initial_bbox'], [100, 200, 140, 240])
            with self.assertRaisesRegex(ValueError, 'already captured'):
                self.master.attach_evidence(events[0], {'snapshot': b'overwrite'})
            self.master.acknowledge_incident(events[0]['key'])
            self.master.confirm_removal(events[0]['key'])
            state = self.master.snapshot()
            self.assertEqual(state['incident']['key'], events[1]['key'])
            self.assertEqual(state['scada']['mask'], 1)
            self.assertIsNone(state['alarm_ack_utc'])
            state['events'][1]['evidence'].clear()
            self.assertEqual(events[1]['evidence'], ['snapshot'])  # snapshot cannot mutate shared event state

    def test_http_serves_three_pages_and_evidence(self):
        self.master.evidence['1-1'] = {'snapshot': b'\xff\xd8jpeg'}
        with create_server(self.master, 0) as server:
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            url = f'http://127.0.0.1:{server.server_port}'
            try:
                for page, text in (('/', b'Live detection'), ('/model', b'Model admin'), ('/plc', b'PLC / SCADA')):
                    with urlopen(url + page) as response:
                        self.assertIn(text, response.read())
                with urlopen(url + '/api/state') as response:
                    self.assertIsNone(json.load(response)['frame'])
                with self.assertRaises(HTTPError) as error:
                    urlopen(url + '/api/frame.jpg')
                self.assertEqual(error.exception.code, 404)
                self.master.observe(self.frame(False), b'\xff\xd8frame')
                with urlopen(url + '/api/frame.jpg') as response:
                    self.assertEqual(response.headers.get_content_type(), 'image/jpeg')
                    self.assertEqual(response.read(), b'\xff\xd8frame')
                with urlopen(url + '/api/evidence/1-1/snapshot.jpg') as response:
                    self.assertEqual(response.read(), b'\xff\xd8jpeg')
                for path in ('/api/evidence/1-1/../../x.jpg', '/api/figure/secret.png'):
                    with self.assertRaises(HTTPError) as error:
                        urlopen(url + path)
                    self.assertEqual(error.exception.code, 404)
                request = Request(url + '/api/run', b'{"belt":"P1","scenario":"FOREIGN_MATERIAL"}',
                                  {'Content-Type': 'application/json'})
                with self.assertRaises(HTTPError) as error:
                    urlopen(request)
                self.assertEqual(error.exception.code, 404)
            finally:
                server.shutdown()
                thread.join()

    def test_advait_return_is_present_on_every_dashboard_page(self):
        return_url = 'http://localhost:3000/demos/?demo=beltpulse&from=logo#cctv-intelligence'
        with create_server(self.master, 0, return_url=return_url) as server:
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            try:
                for page in ('/', '/model', '/plc'):
                    with urlopen(f'http://127.0.0.1:{server.server_port}{page}') as response:
                        self.assertIn(
                            b'content="http://localhost:3000/demos/?demo=beltpulse&amp;from=logo#cctv-intelligence"',
                            response.read(),
                        )
            finally:
                server.shutdown()
                thread.join()

    def test_recording_supports_byte_ranges_without_accessing_arbitrary_files(self):
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'recording.mp4'
            path.write_bytes(b'0123456789')
            self.master.runner = SimpleNamespace(replay=True, source=str(path))
            with create_server(self.master, 0) as server:
                thread = threading.Thread(target=server.serve_forever)
                thread.start()
                base = f'http://127.0.0.1:{server.server_port}'
                try:
                    for header, expected in (('bytes=2-5', b'2345'), ('bytes=-3', b'789'),
                                             ('bytes=7-', b'789')):
                        req = Request(base + '/api/recording.mp4', headers={'Range': header})
                        with urlopen(req) as response:
                            self.assertEqual(response.status, 206)
                            self.assertEqual(response.read(), expected)
                    for header in ('bytes=100-', 'bytes=5-3', 'bytes=0-1,4-5', 'bytes=-0'):
                        with self.assertRaises(HTTPError) as error:
                            urlopen(Request(base + '/api/recording.mp4', headers={'Range': header}))
                        self.assertEqual(error.exception.code, 416)
                    with urlopen(base + '/api/recording.mp4') as response:
                        self.assertEqual(response.read(), b'0123456789')
                finally:
                    server.shutdown()
                    thread.join()
            self.master.runner = None

    def test_http_ack_and_remove_apply_to_the_displayed_alarm(self):
        self.master.observe(self.frame(False), b'jpeg')
        event = self.master.publish_alarm(1, 0.2, time.monotonic_ns(), TIMING)
        with create_server(self.master, 0) as server:
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            url = f'http://127.0.0.1:{server.server_port}'

            def post(path, key):
                request = Request(url + path, json.dumps({'event_key': key}).encode(),
                                  {'Content-Type': 'application/json'})
                with urlopen(request) as response:
                    return json.load(response)

            try:
                for path, key in (('/api/ack', '0-0'), ('/api/remove', event['key'])):
                    with self.assertRaises(HTTPError) as error:
                        post(path, key)
                    self.assertEqual(error.exception.code, 400)
                self.assertEqual(post('/api/ack', event['key'])['mask'], 1)
                self.assertEqual(post('/api/remove', event['key'])['event_key'], event['key'])
                with urlopen(url + '/api/state') as response:
                    state = json.load(response)
                self.assertEqual(state['scada']['mask'], 0)
                self.assertIsNotNone(state['incident']['removed_utc'])
            finally:
                server.shutdown()
                thread.join()
