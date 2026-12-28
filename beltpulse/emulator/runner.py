"""CCTV capture and trained ConveyorGuard inference for the dashboard."""
import logging
import hashlib
import math
import time
from pathlib import Path
from uuid import uuid4

import cv2
import numpy as np

from conveyorguard.inference import AnomalyEngine, BeltROI, overlay_cam
from .foreground import CleanBeltModel, verified_objects
from .localization import appearance, regions
from .tracking import MultiObjectTracker

LOG = logging.getLogger(__name__)

# Per-object classifier score needed to localize, and peak score needed to register, an anomaly.
REGISTER_SCORE = .5
CLEAN_COOLDOWN_S = 1.
PREROLL_S = 3.
ROI_REFRESH_FRAMES = 12
# The displayed video trails the analysis by this long, so each box is ready for the frame it belongs to.
LOOKAHEAD_S = .6
# A replay analyses every REPLAY_STEP-th frame, the same frames on every run, speed and machine. When the model is
# slower than that, the video waits for it; frames are never skipped to keep up, or a short-lived object is missed.
REPLAY_STEP = 6
# How far the replay clock may run past the frame being analysed before the video has to wait.
CLOCK_SLACK_S = LOOKAHEAD_S / 2
LOCALIZE_SCORE = .1


def _ms(ns):
    return round(ns / 1e6, 2)


def _draw(image, roi, tracks):
    out = image.copy()
    if roi:
        x1, y1, x2, y2 = roi
        cv2.rectangle(out, (x1, y1), (x2 - 1, y2 - 1), (120, 220, 90), 1)
    for track in tracks:
        if not track['observed'] or track['tracking_status'] != 'tracking':
            continue
        x1, y1, x2, y2 = track['bbox']
        color = (60, 60, 255)
        cv2.rectangle(out, (x1, y1), (x2 - 1, y2 - 1), color, 3)
        label = f"{track['anomaly_id']} {'object' if track.get('source') == 'verified_object' else 'attention region'}"
        (w, h), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, .6, 2)
        x, y = max(0, min(x1, out.shape[1] - w - 10)), max(y1 - 8, h + 8)
        cv2.rectangle(out, (x, y - h - 8), (x + w + 10, y + 4), color, -1)
        cv2.putText(out, label, (x + 5, y - 2), cv2.FONT_HERSHEY_SIMPLEX, .6, (255, 255, 255), 2)
    return out


def _encode(image, quality):
    ok, jpeg = cv2.imencode('.jpg', image, [cv2.IMWRITE_JPEG_QUALITY, quality])
    if not ok:
        raise RuntimeError('Could not encode the ConveyorGuard frame')
    return jpeg.tobytes()


class CctvRunner:
    def __init__(self, master, selection, weights, roi_weights, device, source, start, stride, max_frames, replay,
                 *, realtime=True):
        self.master, self.selection, self.source = master, selection, source
        self.start, self.stride, self.max_frames, self.replay = start, stride, max_frames, replay
        self.realtime = realtime and replay
        if replay:
            with Path(source).open('rb') as video:
                self.video_id = hashlib.file_digest(video, 'sha256').hexdigest()
            self.playback_source = source
        else:
            self.video_id = uuid4().hex
        self.engine, self.roi = AnomalyEngine(master.arch, weights, device), BeltROI(roi_weights)
        if self.realtime:
            self.roi.refresh_every = ROI_REFRESH_FRAMES
        warm = np.zeros((720, 1280, 3), np.uint8)
        if replay:
            self.times, self.timestamp_source = self._timeline()
            cap = self._open()
            try:
                ok, warm = cap.read()
                if not ok:
                    raise ValueError(f'No CCTV frame at index {start}; check the video and --start-frame')
            finally:
                cap.release()
        for _ in range(3):
            self.engine.gradcam(self.engine.score(self.roi.crop(warm))[1])

    def set_playback_source(self, source):
        original, playback = cv2.VideoCapture(self.source), cv2.VideoCapture(str(source))
        try:
            if not playback.isOpened():
                raise ValueError(f'Cannot open playback recording: {source}')
            for prop, label in ((cv2.CAP_PROP_FRAME_COUNT, 'frame count'),
                                (cv2.CAP_PROP_FPS, 'frame rate'),
                                (cv2.CAP_PROP_FRAME_WIDTH, 'width'),
                                (cv2.CAP_PROP_FRAME_HEIGHT, 'height')):
                a, b = original.get(prop), playback.get(prop)
                if not math.isfinite(a) or not math.isfinite(b) or a <= 0 or abs(a - b) > .01:
                    raise ValueError(f'Playback recording {label} does not match the inference recording')
            self.playback_source = str(source)
        finally:
            original.release()
            playback.release()

    def _timeline(self):
        """Presentation time of every frame. The browser plays by these, and frame-index seeks are inexact."""
        cap = cv2.VideoCapture(self.source)
        try:
            fps = cap.get(cv2.CAP_PROP_FPS)
            times = []
            while cap.grab():
                times.append(cap.get(cv2.CAP_PROP_POS_MSEC) / 1000)
        finally:
            cap.release()
        if not times:
            raise ValueError('CCTV source has no decodable frames')
        if all(math.isfinite(t) for t in times) and all(b > a for a, b in zip(times, times[1:])):
            return times, 'video_pts'
        if not math.isfinite(fps) or fps <= 0:
            raise ValueError('Recording must supply a valid frame rate for timestamp mapping')
        LOG.warning('Video timestamps unavailable/non-monotonic; using frame index / FPS')
        return [i / fps for i in range(len(times))], 'frame_index_fps'

    def _open(self):
        cap = cv2.VideoCapture(self.source)
        if not cap.isOpened():
            cap.release()
            raise RuntimeError('Could not open CCTV source')
        if self.replay and self.start >= len(self.times):
            cap.release()
            raise ValueError(f'No CCTV frame at index {self.start}; check the video and --start-frame')
        if self.replay and self.start and self.timestamp_source == 'video_pts':
            # Seeks can land after the requested frame; decode forward to the exact one.
            goal, rewound = self.times[self.start - 1], False
            if not cap.set(cv2.CAP_PROP_POS_FRAMES, max(0, self.start - 150)):
                cap.release()
                raise ValueError(f'CCTV source cannot seek to frame {self.start}')
            while True:
                if not cap.grab():
                    cap.release()
                    raise ValueError(f'CCTV source cannot seek to frame {self.start}')
                pts = cap.get(cv2.CAP_PROP_POS_MSEC) / 1000
                if pts > goal + 1e-4 and not rewound:
                    rewound = True
                    cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                    continue
                if pts >= goal - 1e-4:
                    break
        elif self.start and not cap.set(cv2.CAP_PROP_POS_FRAMES, self.start):
            cap.release()
            raise ValueError(f'CCTV source cannot seek to frame {self.start}')
        return cap

    def _preroll(self, model, fps):
        """Learn the clean belt from footage just before the start point, as a running monitor would have."""
        first = max(0, int(self.start - PREROLL_S * fps))
        if self.start - first < fps:
            return
        cap = cv2.VideoCapture(self.source)
        try:
            for frame in range(first, self.start, max(1, int(fps * .25))):
                if not cap.set(cv2.CAP_PROP_POS_FRAMES, frame):
                    break
                ok, image = cap.read()
                if not ok:
                    break
                belt = self.roi.crop(image)
                if self.roi.last_box and self.engine.score(belt)[0] < self.selection['threshold_off']:
                    model.learn(image, self.roi.last_box)
        finally:
            cap.release()
            self.roi.last_box = None

    def __call__(self):
        master = self.master
        confirm = self.selection['debounce']
        tracker = MultiObjectTracker(k=confirm['k'], n=confirm['n'], threshold=self.selection['threshold_on'],
                                     max_gap_s=.75 if self.realtime else .5, min_peak=REGISTER_SCORE,
                                     verified_weight=max(1, confirm['k'] / 2))
        clean = CleanBeltModel()
        last_positive, last_seconds, interval = -math.inf, None, None
        registered = {}
        self.roi.last_box = None
        cap = self._open()
        fps = cap.get(cv2.CAP_PROP_FPS)
        if not math.isfinite(fps) or fps <= 0:
            if self.replay:
                cap.release()
                raise ValueError('Recording must supply a valid frame rate for timestamp mapping')
            LOG.warning('Capture FPS unavailable; using nominal 25 FPS for display, timestamps use elapsed time')
            fps = 25
        total_frames = len(self.times) if self.replay else None
        if self.replay:
            end = self.times[-1] + (self.times[-1] - self.times[-2] if total_frames > 1 else 1 / fps)
        index, used = -1, 0
        sample_step = self.stride * REPLAY_STEP if self.realtime else self.stride
        start = time.monotonic()
        last_frame = start
        camera_ready = False
        eof = False
        try:
            if self.replay and self.start:
                self._preroll(clean, fps)
            if self.realtime:
                master.begin_playback(self.times[self.start], end, LOOKAHEAD_S)
            while not master.stop_event.is_set():
                if self.realtime:
                    last = total_frames - 1 - self.start
                    if index >= last:
                        eof = True
                        break
                    goal = 0 if index < 0 else min(index + sample_step, last)
                    master.limit_playback(self.times[self.start + goal] + CLOCK_SLACK_S)
                    while index + 1 < goal:
                        if not cap.grab():
                            # Container frame counts can overstate the decodable final frames.
                            if self.start + index + 1 >= total_frames - 3:
                                eof = True
                                break
                            raise RuntimeError(f'Video decode failed before frame {self.start + goal}')
                        index += 1
                    if eof:
                        break
                ok, image = cap.read()
                if not ok:
                    if self.replay:
                        if total_frames and self.start + index + 1 < total_frames - 1:
                            raise RuntimeError(f'Video decode failed before EOF at frame {self.start + index + 1}')
                        eof = True
                        break
                    if camera_ready:
                        master.mark_camera(False)
                        camera_ready = False
                    if time.monotonic() - last_frame >= 5:
                        LOG.warning('No fresh CCTV frames; reopening the capture source')
                        cap.release()
                        cap = cv2.VideoCapture(self.source)
                        last_frame = time.monotonic()
                    master.stop_event.wait(.2)
                    continue
                last_frame = time.monotonic()
                index += 1
                if not self.realtime and index % self.stride:
                    continue
                captured = time.monotonic_ns()
                frame_number = self.start + index
                if self.replay and frame_number >= total_frames:
                    eof = True
                    break
                seconds = time.monotonic() - start
                timestamp_source = 'elapsed_monotonic'
                if self.replay:
                    seconds, timestamp_source = self.times[frame_number], self.timestamp_source
                if not camera_ready:
                    master.mark_camera(True)
                    camera_ready = True
                belt = self.roi.crop(image)
                cropped = time.monotonic_ns()
                score, window = self.engine.score(belt)
                scored = time.monotonic_ns()
                timing = {'roi_ms': _ms(cropped - captured), 'infer_ms': _ms(scored - cropped)}
                cam, detections = None, []
                roi = self.roi.last_box
                flagged = bool(roi) and score >= LOCALIZE_SCORE
                if flagged:
                    t = time.monotonic_ns()
                    known = [(track.predict(seconds), track.score) for track in tracker.tracks
                             if track.source == 'verified_object']
                    detections = verified_objects(clean, self.engine, image, roi, REGISTER_SCORE, appearance, known)
                    timing['object_ms'] = _ms(time.monotonic_ns() - t)
                    if not detections and score >= REGISTER_SCORE:
                        # Not yet enough clean belt to localize objects; fall back to classifier attention.
                        cam = self.engine.gradcam(window)
                        detections = regions(cam, image, roi, score)
                if last_seconds is not None and seconds > last_seconds:
                    step = seconds - last_seconds
                    interval = step if interval is None else .8 * interval + .2 * step
                    if self.realtime:
                        tracker.max_gap_s = min(3., max(.75, 4 * interval))
                last_seconds = seconds
                tracks = tracker.update(detections, frame_number, seconds)
                if score >= self.selection['threshold_off']:
                    last_positive = seconds
                elif roi and seconds - last_positive >= CLEAN_COOLDOWN_S:
                    clean.learn(image, roi)
                active = any(t['observed'] for t in tracks)
                timing['decide_ms'] = _ms(time.monotonic_ns() - scored)
                meta = {'index': frame_number, 'seconds': seconds, 'score': score,
                        'active': active, 'fps': round((used + 1) / max(last_frame - start, .001), 1),
                        'size': list(image.shape[1::-1]), 'roi': roi, 'video_id': self.video_id,
                        'timestamp_source': timestamp_source, 'source_fps': fps,
                        'frames_decoded': index + 1,
                        'total_frames': total_frames, 'stride': sample_step}
                for track in tracks:
                    track_id = track['tracking_id']
                    if track_id in registered:
                        track['anomaly_id'] = registered[track_id]
                    if not track['observed'] or track_id in registered:
                        continue
                    event = master.register_anomaly(track, meta, captured, timing)
                    if event is None:
                        continue
                    registered[track_id] = track['anomaly_id'] = event['anomaly_id']
                    try:
                        if cam is None:
                            cam = self.engine.gradcam(window)
                        master.attach_evidence(event, {
                            'snapshot': _encode(_draw(image, roi, [track]), 88),
                            'gradcam': _encode(cv2.cvtColor(overlay_cam(window, cam), cv2.COLOR_RGB2BGR), 88),
                            'crop': _encode(image[track['bbox'][1]:track['bbox'][3],
                                                  track['bbox'][0]:track['bbox'][2]], 92),
                        })
                    except (cv2.error, ValueError, OSError, RuntimeError) as exc:
                        LOG.exception('Evidence capture failed for %s', event['key'])
                        master.evidence_failure(event, exc)
                annotated = _draw(image, roi, tracks)
                used += 1
                if annotated.shape[1] > 960:
                    scale = 960 / annotated.shape[1]
                    annotated = cv2.resize(annotated, None, fx=scale, fy=scale)
                jpeg = _encode(annotated, 80)
                timing['frame_ms'] = _ms(time.monotonic_ns() - captured)
                master.observe(meta, jpeg, timing=timing, tracks=tracks)
                if self.max_frames is not None and used >= self.max_frames:
                    break
                if self.replay and not self.realtime:
                    master.stop_event.wait(max(0, self.stride / fps - (time.monotonic() - last_frame)))
                elif self.realtime:
                    upcoming = self.times[min(self.start + index + sample_step, total_frames - 1)]
                    master.stop_event.wait(max(0, (upcoming - master.playback_position()) / master.playback_rate))
            if eof and self.realtime:
                # Let the delayed display reach the end before the run is reported finished.
                master.limit_playback(None)
                master.stop_event.wait(max(0, (end - master.playback_position() + LOOKAHEAD_S) / master.playback_rate))
        finally:
            cap.release()
            master.finish_tracks(tracker.finish(), eof=eof, decoded_frames=index + 1)
