"""ConveyorGuard trained inference feeding BeltPulse's PLC/SCADA simulator, placed on the Dipka P1 belt."""
import logging
import json
import math
import threading
import time
from collections import deque
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from beltpulse.domain import EVENT, HEALTH, RECEIPT, STATE, Detection, Kind, join32
from .service import ScadaSimulator, protocol_trace
from .site import Site, Track

LOG = logging.getLogger(__name__)
SOURCE = 'conveyorguard'
# Selectable replay speeds: fraction of the recording's own speed -> the label shown to the operator.
PLAYBACK_SPEEDS = {.5: '1×', .25: '0.5×'}
KIND = Kind.FOREIGN_MATERIAL
EVIDENCE_KINDS = ('snapshot', 'gradcam', 'crop')
# Proposed plant budget from docs/ARCHITECTURE.md; capture/transmit (120 ms) cannot be measured on a recording.
BUDGET = (('Inference (ROI + classifier)', 150), ('Decision / validation', 100),
          ('Gateway + PLC receipt', 150), ('SCADA visibility', 250))
REGISTERS = (
    ('EventIn', EVENT, 'Sequence high'), ('EventIn', EVENT + 1, 'Sequence low'),
    ('EventIn', EVENT + 2, 'Anomaly code'), ('EventIn', EVENT + 3, 'Confidence ‰'),
    ('EventIn', EVENT + 4, 'Camera ID'), ('EventIn', EVENT + 5, 'Frame age ms'),
    ('EventIn', EVENT + 6, 'Schema version'),
    ('HealthIn', HEALTH, 'Heartbeat high'), ('HealthIn', HEALTH + 1, 'Heartbeat low'),
    ('HealthIn', HEALTH + 2, 'Pipeline health'),
    ('Receipt', RECEIPT, 'Processed seq high'), ('Receipt', RECEIPT + 1, 'Processed seq low'),
    ('Receipt', RECEIPT + 2, 'Result'),
    ('State', STATE, 'Latched alarm mask'), ('State', STATE + 1, 'AI health'),
)


def _ms(ns):
    return round(ns / 1e6, 2)


def _stats(values):
    data = sorted(v for v in values if v is not None)
    if not data:
        return None
    rank = lambda q: data[max(0, math.ceil(len(data) * q) - 1)]
    return {'n': len(data), 'p50': round(rank(.5), 1), 'p95': round(rank(.95), 1), 'max': round(data[-1], 1)}


class Master(ScadaSimulator):
    def __init__(self, arch, threshold, source_label, threshold_off=None, model_info=None, evidence_dir=None):
        if not math.isfinite(threshold) or not 0 < threshold <= 1:
            raise ValueError('Invalid ConveyorGuard threshold')
        self.session_id = uuid4().hex
        self.evidence_dir = Path(evidence_dir) / self.session_id if evidence_dir is not None else None
        if self.evidence_dir is not None:
            self.evidence_dir.mkdir(parents=True, exist_ok=False)
        super().__init__()
        self.site = Site(self.runtime.belts)
        self.belt, self.camera = self.site.belt['id'], self.site.camera['id']
        if self.belt not in self.runtime.modbus_belts:
            super().close()
            raise ValueError('The monitored belt must use the Modbus TCP route')
        self.arch, self.threshold, self.threshold_off = arch, threshold, threshold_off
        self.source_label, self.model_info = source_label, model_info or {}
        # The receiver's confidence gate is the trained alarm threshold, not the synthetic demo gate.
        self.runtime.cfg['min_confidence'][KIND.name] = threshold
        self.status, self.message = 'idle', 'Select Start replay to begin scoring CCTV frames'
        self.stop_event, self.closing = threading.Event(), threading.Event()
        self.worker = self.runner = None
        self.video = threading.Condition()
        self.jpeg, self.jpeg_seq = None, 0
        self.events, self.evidence = [], {}
        self.telemetry = {k: deque(maxlen=600) for k in ('roi_ms', 'infer_ms', 'cam_ms', 'frame_ms')}
        self.playback_rate = .5
        self._reset()

    def _reset(self):
        self.frame, self.track = None, None
        self.incident = None
        self.timeline = deque(maxlen=900)
        self.unbound, self.frames_scored = [], 0
        self.object_tracks = {}
        self.video_completed, self.frames_decoded = False, 0
        self.playback_epoch, self.playback_start, self.playback_duration, self.playback_frozen = None, 0, None, None
        self.playback_lookahead = 0
        self.playback_limit = None

    def begin_playback(self, start, duration, lookahead=0):
        """Start the analysis clock; the displayed video trails it by `lookahead` seconds."""
        with self.lock:
            self.playback_start, self.playback_duration, self.playback_lookahead = start, duration, lookahead
            self.playback_epoch = time.monotonic()
            self.status = 'running'
            label = PLAYBACK_SPEEDS.get(self.playback_rate, f'{self.playback_rate:g}×')
            self.message = f'Playing recording at {label} speed; the video waits whenever the model is still analysing'

    def limit_playback(self, position):
        """Hold the replay clock at `position` (recording seconds) until the limit moves on; None removes it."""
        with self.lock:
            self.playback_position()  # time already spent waiting at the old limit is not replayed later
            self.playback_limit = position

    def playback_position(self):
        with self.lock:
            if self.playback_frozen is not None:
                return self.playback_frozen
            if self.playback_epoch is None:
                return None
            position = self.playback_start + max(0, time.monotonic() - self.playback_epoch) * self.playback_rate
            if self.playback_limit is not None and position > self.playback_limit:
                self.playback_epoch += (position - self.playback_limit) / self.playback_rate
                position = self.playback_limit
            return min(position, self.playback_duration)

    def close(self):
        self.closing.set()
        with self.video:
            self.video.notify_all()
        if self.worker and self.worker.is_alive():
            self.stop_event.set()
            self.worker.join()
        super().close()

    # ---- run lifecycle ----------------------------------------------------------------------------------
    def _clear_results(self):
        """Forget earlier results so the dashboard starts clean. Saved evidence files stay on disk; run numbers (and so
        event keys and filenames) keep counting up, so nothing already saved is ever overwritten."""
        self._reset()
        self.events, self.evidence = [], {}
        with self.video:
            self.jpeg = None
        # Demo-only: a new replay starts from a clear SCADA picture, like an operator reset after inspection.
        plc = self.runtime.modbus_plc
        with plc.lock:
            plc.rows[self.belt]['mask'] = 0
        self.acks.discard((self.belt, KIND.name))

    def clear(self):
        """Wipe the on-screen results of finished runs (for example when the dashboard is reopened for a demo)."""
        with self.lock:
            if self.worker and self.worker.is_alive():
                raise ValueError('A replay is running; stop it before clearing the results')
            self._clear_results()
            self.status, self.message = 'idle', 'Select Start replay to begin scoring CCTV frames'
            return {'status': 'CLEARED'}

    def start(self, speed=None):
        with self.lock:
            if self.worker and self.worker.is_alive():
                raise ValueError('Inference is already running')
            if speed is not None:
                if isinstance(speed, bool) or speed not in tuple(PLAYBACK_SPEEDS):
                    raise ValueError(f'Playback speed must be one of {", ".join(map(str, PLAYBACK_SPEEDS))}')
                self.playback_rate = float(speed)
            if self.runner is None:
                raise RuntimeError('No ConveyorGuard source configured')
            self.stop_event.clear()
            self.run_number += 1
            self._clear_results()
            self.status, self.message = 'loading', 'Opening CCTV source'
            self.worker = threading.Thread(target=self._work, args=(self.runner,), daemon=True)
            self.worker.start()

    def _work(self, runner):
        try:
            runner()
            with self.lock:
                self.status, self.message = (
                    ('stopped', 'Inference stopped by operator') if self.stop_event.is_set() else
                    ('finished', 'Recording finished') if self.frame else
                    ('error', 'Source ended before a frame could be scored'))
                if self.status == 'finished' and getattr(runner, 'max_frames', None) and not self.video_completed:
                    self.message = 'Configured frame limit reached before EOF'
        except Exception as exc:
            LOG.exception('ConveyorGuard inference failed')
            with self.lock:
                self.status, self.message = 'error', str(exc)
        finally:
            with self.lock:
                self.playback_frozen = self.playback_position()
                if self.track and self.track.in_view:
                    self.track.lost()
                try:
                    self.mark_camera(False)
                except (OSError, RuntimeError) as exc:
                    LOG.exception('Could not mark AI unavailable')
                    self.status, self.message = 'error', str(exc)
                if self.evidence_dir is not None:
                    try:
                        (self.evidence_dir / f'run-{self.run_number}.json').write_text(
                            json.dumps(self.report(), indent=2))
                    except (OSError, ValueError, TypeError) as exc:
                        LOG.exception('Could not persist replay report')
                        self.status, self.message = 'error', f'Report persistence failed: {exc}'

    # ---- inputs from the ConveyorGuard pipeline ---------------------------------------------------------
    def publish_alarm(self, event_id, score, captured_ns, timing):
        """Register an independent event and deliver its advisory alarm to the PLC simulator."""
        with self.lock:
            if self.stop_event.is_set():
                return None
            event = {
                'key': f'{self.run_number}-{event_id}', 'run': self.run_number, 'event_id': event_id,
                'utc': datetime.now(timezone.utc).isoformat(timespec='milliseconds'), 'camera': self.site.camera,
                'score': score, 'peak': score, 'frame': None, 'raised_s': None, 'cleared_s': None,
                'position': None, 'receipt': None, 'scada': None, 'error': None, 'trace': [], 'stages': [],
                'budget': [], 'total_ms': None, 'evidence': [], 'ack_utc': None, 'removed_utc': None,
                'anomaly_id': f"ANM-{sum(e['run'] == self.run_number for e in self.events) + 1:03d}", 'session_id': self.session_id,
                'uid': f'{self.session_id}:{self.run_number}:{event_id}',
                'classification': 'foreign_material', 'score_type': 'frame_anomaly_score',
                'localization': 'approximate_gradcam', 'tracking_status': 'pending',
                'history': [], 'evidence_error': None, 'evidence_files': {},
            }
            self.events.append(event)
            self.unbound.append(event)
            self._deliver(event, captured_ns, timing)
            return event

    def register_anomaly(self, track, meta, captured_ns, timing):
        with self.lock:
            existing = next((e for e in self.events if e['run'] == self.run_number and
                             e.get('tracking_id') == track['tracking_id']), None)
            if existing is not None:
                return existing
            # Evidence/Grad-CAM processing is measured before the gateway's freshness check.
            timing = {**timing, 'frame_ms': _ms(time.monotonic_ns() - captured_ns)}
            event = self.publish_alarm(track['tracking_id'], track['score'], captured_ns, timing)
            if event is None:
                return None
            event.update(video_id=meta['video_id'], tracking_id=track['tracking_id'], frame=meta['index'],
                         localization=track.get('source', 'attention_region'),
                         first_seen_s=track.get('first_seconds', meta['seconds']),
                         first_seen_frame=track.get('first_frame', meta['index']),
                         frame_s=meta['seconds'], raised_s=meta['seconds'], bbox=list(track['bbox']),
                         timestamp_source=meta.get('timestamp_source', 'frame_index_fps'),
                         initial_bbox=list(track['bbox']), frame_size=meta['size'],
                         history=[{'frame': None, 'seconds': s, 'bbox': list(b), 'score': None}
                                  for s, b in track.get('trail', [])[:-1]],
                         tracking_status='tracking', last_frame=meta['index'], last_s=meta['seconds'])
            if meta.get('roi'):
                chainage, lateral = self.site.locate(track['bbox'], meta['roi'])
                event['position'] = {'chainage_m': chainage, 'zone': self.site.zone(chainage), 'lateral_pct': lateral}
                self.object_tracks[event['key']] = Track(self.site, event['key'], chainage, lateral,
                                                         time.monotonic_ns())
            self.unbound.remove(event)
            return event

    def attach_evidence(self, event, files):
        with self.lock:
            if event['key'] in self.evidence:
                raise ValueError(f"Evidence already captured for {event['key']}")
            self.evidence[event['key']] = {}
            for kind in EVIDENCE_KINDS:
                if not files.get(kind):
                    continue
                data = files[kind]
                if self.evidence_dir is not None:
                    path = self.evidence_dir / f"{event['key']}-{kind}.jpg"
                    with path.open('xb') as f:
                        f.write(data)
                    event['evidence_files'][kind] = f'{self.session_id}/{path.name}'
                    data = path
                self.evidence[event['key']][kind] = data
                event['evidence'].append(kind)
            if self.evidence_dir is not None:
                with (self.evidence_dir / f"{event['key']}.json").open('x') as f:
                    json.dump(event, f, indent=2)

    def evidence_failure(self, event, error):
        with self.lock:
            event['evidence_error'] = str(error)

    def evidence_image(self, key, kind):
        with self.lock:
            data = self.evidence.get(key, {}).get(kind)
            return data.read_bytes() if isinstance(data, Path) else data

    def _update_tracks(self, tracks, meta=None):
        current = {e.get('tracking_id'): e for e in self.events if e['run'] == self.run_number}
        now = time.monotonic_ns()
        for track in tracks:
            event = current.get(track['tracking_id'])
            if event is None:
                continue
            event['tracking_status'] = track['tracking_status']
            if track['observed']:
                event.update(bbox=list(track['bbox']), last_frame=track['frame'], last_s=track['seconds'],
                             peak=max(event['peak'], track['score']), velocity=list(track.get('velocity', (0, 0, 0, 0))))
                event['history'].append({'frame': track['frame'], 'seconds': track['seconds'],
                                         'bbox': list(track['bbox']), 'score': track['score']})
                if meta and meta.get('roi'):
                    chainage, lateral = self.site.locate(track['bbox'], meta['roi'])
                    obj = self.object_tracks.get(event['key'])
                    if obj:
                        obj.update(chainage, lateral, now)
            else:
                obj = self.object_tracks.get(event['key'])
                if obj:
                    obj.lost()
                if track['tracking_status'] in ('left', 'ended'):
                    event['cleared_s'] = track['seconds']
        self.track = (self.object_tracks.get(self.incident['key']) if self.incident and
                      self.incident['tracking_status'] in ('tracking', 'occluded') else None)

    def finish_tracks(self, tracks, *, eof=False, decoded_frames=None):
        with self.lock:
            self._update_tracks(tracks)
            self.video_completed = eof
            if decoded_frames is not None:
                self.frames_decoded = decoded_frames

    def _deliver(self, event, captured_ns, timing):
        gateway, trace = self.runtime.gateway(self.belt), event['trace']
        start = time.perf_counter_ns()
        detection = Detection(
            self.belt, self.camera, KIND, event['score'], captured_ns, source=SOURCE,
            evidence=f"run:{event['run']}/event:{event['event_id']}/camera:{self.camera}",
        )
        self.scada.trace = protocol_trace(trace, 'SCADA reader', start)
        self.runtime.transport.trace = protocol_trace(trace, 'Gateway', start)
        try:
            event['receipt'] = gateway.send(detection)
            if event['receipt']['status'] == 'ACCEPTED':
                if self.incident is None or self.incident['removed_utc'] is not None:
                    self.acks.discard((self.belt, KIND.name))
                    self.incident, self.track = event, None
        except (ValueError, RuntimeError, OSError) as exc:
            event['error'] = str(exc)
        finally:
            sent = time.perf_counter_ns()
            self.runtime.transport.trace = None
            try:
                event['scada'] = self.read_scada(self.belt)
            except (OSError, RuntimeError) as exc:
                event['error'] = '; '.join(filter(None, (event['error'], f'SCADA read: {exc}')))
            finally:
                self.scada.trace = None
                self.runtime.transport.close()
        done = time.perf_counter_ns()
        write_ack = next((t['at_ms'] for t in trace if t['channel'] == 'Gateway' and t['direction'] == 'RX'
                          and t['fc'] == 16), _ms(sent - start))
        gateway_ms, scada_ms = _ms(sent - start), _ms(done - sent)
        roi, infer, decide = timing.get('roi_ms'), timing.get('infer_ms'), timing.get('decide_ms')
        event['stages'] = [
            {'name': 'Belt ROI · YOLO11n', 'ms': roi, 'path': 'vision'},
            {'name': f'Classifier · {self.arch}', 'ms': infer, 'path': 'vision'},
            {'name': 'Localization + per-track confirmation', 'ms': decide, 'path': 'vision'},
            {'name': 'Gateway validate · journal · FC16 write', 'ms': write_ack, 'path': 'plc'},
            {'name': 'PLC validate · latch · receipt (FC03 poll)', 'ms': round(gateway_ms - write_ack, 2),
             'path': 'plc'},
            {'name': 'SCADA alarm readback (FC03)', 'ms': scada_ms, 'path': 'scada'},
        ]
        measured = ((roi or 0) + (infer or 0), decide or 0, gateway_ms, scada_ms)
        event['budget'] = [{'name': n, 'budget_ms': b, 'ms': round(m, 2)} for (n, b), m in zip(BUDGET, measured)]
        event['total_ms'] = round((timing.get('frame_ms') or sum(measured[:2])) + _ms(done - start), 2)

    def observe(self, meta, jpeg, box=None, evidence=None, cg_events=(), timing=None, *, tracks=None):
        """One scored CCTV frame: video, timeline, position tracking and per-event evidence."""
        with self.lock:
            if self.stop_event.is_set():
                return
            now = time.monotonic_ns()
            self.frame = meta
            self.frames_scored += 1
            self.frames_decoded = meta.get('frames_decoded', self.frames_decoded)
            self.timeline.append((meta['seconds'], round(meta['score'], 5), meta['active']))
            for key, value in (timing or {}).items():
                if value is not None and key in self.telemetry:
                    self.telemetry[key].append(value)
            self.status, self.message = 'running', 'Scoring CCTV frames'
            for event in self.unbound:
                event['frame'], event['frame_s'] = meta['index'], meta['seconds']
            self.unbound = []
            if tracks is None:
                self._track(meta, box, now)
            else:
                self._update_tracks(tracks, meta)
            current = {e['event_id']: e for e in self.events if e['run'] == self.run_number}
            for rec in cg_events:
                if rec['event_id'] in current:
                    current[rec['event_id']].update(peak=rec['peak_score'], raised_s=rec['raised_at_s'],
                                                    cleared_s=rec['cleared_at_s'])
            for event_id, files in (evidence or {}).items():
                if event_id in current:
                    key = current[event_id]['key']
                    if key in self.evidence:
                        continue
                    self.evidence[key] = files
                    current[event_id]['evidence'] = [k for k in EVIDENCE_KINDS if files.get(k)]
            self.mark_camera(True)
            with self.video:
                self.jpeg, self.jpeg_seq = jpeg, self.jpeg_seq + 1
                self.video.notify_all()

    def mark_camera(self, healthy):
        with self.lock:
            try:
                self.runtime.gateway(self.belt).heartbeat(self.belt, healthy)
            except (OSError, RuntimeError):
                if not healthy:
                    raise
                # A late reply on a busy machine must not end the run and lose the rest of the recording.
                LOG.warning('PLC simulator missed a healthy heartbeat; retrying on the next frame', exc_info=True)
            finally:
                self.runtime.transport.close()

    def _track(self, meta, box, now):
        latest = self.events[-1] if self.events and self.events[-1]['run'] == self.run_number else None
        if box is not None and meta.get('roi') is not None:
            chainage, lateral = self.site.locate(box, meta['roi'])
            meta['position'] = {'chainage_m': chainage, 'zone': self.site.zone(chainage), 'lateral_pct': lateral}
            if latest is not None and meta['active']:
                if latest['position'] is None:
                    latest['position'] = dict(meta['position'])
                if latest is self.incident and latest['removed_utc'] is None:
                    if self.track is None:
                        self.track = Track(self.site, latest['key'], chainage, lateral, now)
                    else:
                        self.track.update(chainage, lateral, now)
                    return
        if self.track and self.track.in_view:
            self.track.lost()

    # ---- operator / SCADA actions -----------------------------------------------------------------------
    def _open_incident(self, event_key):
        incident = self.incident
        if incident is None or event_key != incident['key'] or incident['removed_utc'] is not None:
            raise ValueError('This is not the current alarm. Refresh and check the alarm before acting.')
        return incident

    def acknowledge_incident(self, event_key):
        with self.lock:
            incident = self._open_incident(event_key)
            out = super().acknowledge(self.belt, KIND.name)
            if incident['ack_utc'] is None:
                incident['ack_utc'] = datetime.now(timezone.utc).isoformat(timespec='milliseconds')
            return out

    def confirm_removal(self, event_key):
        with self.lock:
            incident = self._open_incident(event_key)
            if incident['ack_utc'] is None:
                raise ValueError('Acknowledge the alarm before confirming removal.')
            incident['removed_utc'] = datetime.now(timezone.utc).isoformat(timespec='milliseconds')
            self.object_tracks.pop(event_key, None)
            self.track = None
            self.acks.discard((self.belt, KIND.name))
            pending = next((e for e in self.events if e['run'] == self.run_number and e is not incident
                            and e['removed_utc'] is None and (e['receipt'] or {}).get('status') == 'ACCEPTED'), None)
            if pending:
                self.incident = pending
                self.track = self.object_tracks.get(pending['key'])
            else:
                self.runtime.modbus_plc.clear_alarm(self.belt, KIND)
            return {'event_key': event_key, 'removed_utc': incident['removed_utc']}

    def read_scada(self, belt):
        try:
            return super().read_scada(belt)
        finally:
            self.scada.close()

    def reconcile(self, belt):
        with self.lock:
            try:
                return super().reconcile(belt)
            finally:
                self.runtime.transport.close()

    # ---- read models for the dashboard ------------------------------------------------------------------
    def next_jpeg(self, seq, timeout=1.0):
        with self.video:
            if self.jpeg_seq == seq and not self.closing.is_set():
                self.video.wait(timeout)
            return (self.jpeg, self.jpeg_seq) if self.jpeg_seq != seq else (None, seq)

    def last_jpeg(self):
        with self.video:
            return self.jpeg

    def registers(self):
        plc, base = self.runtime.modbus_plc, self.runtime.bank.base[self.belt]
        with plc.lock:
            row = plc.rows[self.belt]
            mask, healthy = plc.state(self.belt)
            words = {EVENT + i: v for i, v in enumerate(row['payload'])}
            words.update({HEALTH + i: v for i, v in enumerate(row['health_words'])})
            words.update({RECEIPT + i: v for i, v in enumerate(row['receipt'])})
            words.update({STATE: mask, STATE + 1: healthy})
            heartbeat = join32(*row['health_words'][:2])
        return {
            'base': base, 'heartbeat': heartbeat,
            'rows': [{'block': b, 'offset': o, 'address': base + o, 'name': n, 'value': words[o]}
                     for b, o, n in REGISTERS],
        }

    def _summary(self, event):
        return {k: v for k, v in event.items() if k not in ('trace', 'scada', 'history')}

    def snapshot(self):
        with self.lock:
            scada = self.read_scada(self.belt)
            now = time.monotonic_ns()
            latest = self.events[-1] if self.events and self.events[-1]['run'] == self.run_number else None
            incident = self.incident
            alarm_ack = incident is not None and (self.belt, KIND.name) in self.acks
            position = self.playback_position()
            state = {
                'belt': self.belt, 'camera': self.site.camera, 'model': self.arch, 'threshold': self.threshold,
                'threshold_off': self.threshold_off, 'source': self.source_label, 'run': self.run_number,
                'status': self.status,
                'playback': {'enabled': bool(getattr(self.runner, 'replay', False) and
                                             getattr(self.runner, 'realtime', False)),
                             'position': position,
                             'holding': self.playback_limit is not None and position == self.playback_limit,
                             'start': self.playback_start, 'lookahead': self.playback_lookahead,
                             'rate': self.playback_rate,
                             'duration': self.playback_duration},
                'message': ('Waiting for fresh scored frames'
                            if self.status == 'running' and not scada['healthy'] else self.message),
                'frame': self.frame, 'video_seq': self.jpeg_seq if self.jpeg else 0, 'timeline': list(self.timeline),
                'scada': scada, 'alarm_ack_utc': incident['ack_utc'] if alarm_ack else None,
                'route': 'Modbus TCP loopback',
                'latest': {k: v for k, v in latest.items() if k != 'history'} if latest else None,
                'incident': self._summary(incident) if incident else None,
                'events': [self._summary(e) for e in self.events],
                'anomaly_count': sum(e['run'] == self.run_number for e in self.events),
                'tracks': [{**obj.view(now, self.playback_rate), 'anomaly_id': e['anomaly_id'], 'tracking_id': e['tracking_id'],
                            'tracking_status': e['tracking_status'], 'seconds': e.get('last_s'),
                            'velocity': e.get('velocity', [0, 0, 0, 0]),
                            'localization': e['localization'],
                            'trail': [[h['seconds'], *h['bbox']] for h in e['history'][-48:]],
                            'bbox': e['bbox'] if e['tracking_status'] == 'tracking' and
                            self.status == 'running' else None}
                           for e in self.events if e['run'] == self.run_number and e.get('tracking_id') is not None
                           and e['removed_utc'] is None and (obj := self.object_tracks.get(e['key'])) is not None
                           ],  # every unresolved anomaly keeps its marker until removal
                'track': self.track.view(now, self.playback_rate) if self.track else None,
                'telemetry': {'frames_scored': self.frames_scored,
                              'frames_decoded': self.frames_decoded, 'video_completed': self.video_completed,
                              **{k: _stats(v) for k, v in self.telemetry.items()}},
                'journal': self.runtime.gateway(self.belt).events(),
                'registers': self.registers(), 'budget_total_ms': 120 + sum(b for _, b in BUDGET),
            }
            return deepcopy(state)

    def report(self):
        with self.lock:
            report = self.snapshot()
            report['video'] = ({k: self.frame.get(k) for k in (
                'video_id', 'index', 'seconds', 'size', 'total_frames', 'source_fps', 'timestamp_source', 'stride')}
                if self.frame else None)
            for key in ('frame', 'timeline', 'registers'):
                report.pop(key)
            report['events'] = deepcopy(self.events)
            report['site'] = self.site.describe()
            report['mode'] = 'ADVISORY SIMULATOR ONLY — no plant connection'
            return report
