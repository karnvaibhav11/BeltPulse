"""Video-time association of approximate object regions, independent of the PLC alarm latch."""
import math
from collections import deque
from dataclasses import dataclass, field


def _iou(a, b):
    area = max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(0, min(a[3], b[3]) - max(a[1], b[1]))
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - area
    return area / union if union else 0


def _contained(a, b):
    """Fraction of the smaller box lying inside the other."""
    area = max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(0, min(a[3], b[3]) - max(a[1], b[1]))
    smaller = min((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1]))
    return area / smaller if smaller else 0


def _center(box):
    return ((box[0] + box[2]) / 2, (box[1] + box[3]) / 2)


def _assignment(costs):
    """Minimum-cost one-to-one assignment (Hungarian); rows <= columns."""
    if not costs:
        return []
    n, m = len(costs), len(costs[0])
    u, v, p, way = [0.] * (n + 1), [0.] * (m + 1), [0] * (m + 1), [0] * (m + 1)
    for row in range(1, n + 1):
        p[0], col = row, 0
        mins, used = [math.inf] * (m + 1), [False] * (m + 1)
        while True:
            used[col], r = True, p[col]
            delta, nxt = math.inf, 0
            for j in range(1, m + 1):
                if not used[j]:
                    value = costs[r - 1][j - 1] - u[r] - v[j]
                    if value < mins[j]:
                        mins[j], way[j] = value, col
                    if mins[j] < delta:
                        delta, nxt = mins[j], j
            for j in range(m + 1):
                if used[j]:
                    u[p[j]] += delta
                    v[j] -= delta
                else:
                    mins[j] -= delta
            col = nxt
            if p[col] == 0:
                break
        while col:
            prev = way[col]
            p[col] = p[prev]
            col = prev
    return [(p[j] - 1, j - 1) for j in range(1, m + 1) if p[j]]


@dataclass
class RegionTrack:
    track_id: int
    box: list
    score: float
    frame: int
    seconds: float
    appearance: tuple = ()
    velocity: tuple = (0., 0., 0., 0.)  # per box edge (x1, y1, x2, y2), pixels per second
    seen: int = 1
    hits: deque = field(default_factory=deque)
    confirmed: bool = False
    peak: float = 0.
    source: str = 'attention_region'
    first_frame: int = 0
    first_seconds: float = 0.
    trail: deque = field(default_factory=lambda: deque(maxlen=48))  # (seconds, box) of each observation
    observed: bool = True
    state: str = 'tentative'

    def predict(self, seconds):
        dt = seconds - self.seconds
        x1, y1, x2, y2 = (edge + speed * dt for edge, speed in zip(self.box, self.velocity))
        x1, x2, y1, y2 = min(x1, x2), max(x1, x2), min(y1, y2), max(y1, y2)
        return [x1, y1, max(x2, x1 + 1), max(y2, y1 + 1)]

    def view(self):
        return {'tracking_id': self.track_id, 'bbox': list(self.box), 'score': self.score,
                'frame': self.frame, 'seconds': self.seconds, 'observed': self.observed,
                'tracking_status': self.state, 'confirmed': self.confirmed, 'peak': self.peak,
                'source': self.source, 'first_frame': self.first_frame,
                'first_seconds': self.first_seconds, 'velocity': list(self.velocity),
                'trail': [(s, list(b)) for s, b in self.trail]}


class MultiObjectTracker:
    def __init__(self, *, k=3, n=5, max_gap_s=.5, threshold=0, min_peak=0, verified_weight=1):
        if not 1 <= k <= n or max_gap_s <= 0 or verified_weight < 1:
            raise ValueError('Invalid object confirmation or occlusion settings')
        self.k, self.n, self.max_gap_s = k, n, max_gap_s
        # A hit on a classifier-verified object is stronger evidence than a hit on an attention region.
        self.verified_weight = verified_weight
        self.threshold, self.min_peak = threshold, min_peak
        self.tracks, self.next_id = [], 1

    def update(self, detections, frame, seconds):
        ended = []
        for track in self.tracks:
            track.observed = False
            if seconds - track.seconds > self.max_gap_s:
                track.state = 'left'
                if track.confirmed:
                    ended.append(track.view())
        self.tracks = [t for t in self.tracks if t.state != 'left']
        predicted = [t.predict(seconds) for t in self.tracks]
        # A merged attention region must not become a third object or steal one of two existing IDs.
        candidates = []
        for detection in detections:
            box = detection['bbox']
            enclosed = sum(box[0] <= _center(p)[0] <= box[2] and box[1] <= _center(p)[1] <= box[3]
                           for p in predicted)
            if enclosed < 2:
                candidates.append(detection)
        costs = []
        for track, prediction in zip(self.tracks, predicted):
            row = []
            px, py = _center(prediction)
            scale = max(20., math.hypot(prediction[2] - prediction[0], prediction[3] - prediction[1]))
            for detection in candidates:
                box = detection['bbox']
                cx, cy = _center(box)
                distance = math.hypot(cx - px, cy - py) / scale
                overlap = _iou(prediction, box)
                appearance = detection.get('appearance', ())
                difference = sum(abs(a - b) for a, b in zip(track.appearance, appearance)) / 2
                area_ratio = ((box[2] - box[0]) * (box[3] - box[1]) /
                              ((prediction[2] - prediction[0]) * (prediction[3] - prediction[1])))
                # An object entering or leaving the frame changes size quickly but keeps containing its old box.
                growing = _contained(prediction, box) >= .6 and .08 < area_ratio < 12
                invalid = ((distance > 1.5 and overlap < .05) or not .15 < area_ratio < 6) and not growing
                row.append(1e6 if invalid else 1 - overlap + .4 * distance + .3 * difference)
            costs.append(row + [2.5] * len(self.tracks))
        used = set()
        for i, j in _assignment(costs):
            if j >= len(candidates) or costs[i][j] >= 2.5:
                continue
            track, detection = self.tracks[i], candidates[j]
            box = detection['bbox']
            dt = seconds - track.seconds
            if dt > 0:
                # Edges move independently: an object entering the frame grows from one side only.
                weight = .5 if track.seen > 1 else 1.
                track.velocity = tuple((1 - weight) * a + weight * (b - c) / dt
                                       for a, b, c in zip(track.velocity, box, track.box))
            track.seen += 1
            track.trail.append((seconds, list(box)))
            track.box, track.score = list(box), detection['score']
            track.source = detection.get('source', track.source)
            track.frame, track.seconds, track.observed = frame, seconds, True
            track.appearance = detection.get('appearance', ())
            used.add(j)
        for j, detection in enumerate(candidates):
            if j not in used and detection['score'] >= self.threshold:
                created = RegionTrack(self.next_id, list(detection['bbox']), detection['score'],
                                      frame, seconds, detection.get('appearance', ()),
                                      source=detection.get('source', 'attention_region'),
                                      first_frame=frame, first_seconds=seconds)
                created.trail.append((seconds, list(detection['bbox'])))
                self.tracks.append(created)
                self.next_id += 1
        for track in self.tracks:
            hit = track.observed and track.score >= self.threshold
            track.hits.append((self.verified_weight if track.source == 'verified_object' else 1) if hit else 0)
            while len(track.hits) > self.n:
                track.hits.popleft()
            if track.observed:
                track.peak = max(track.peak, track.score)
            # A score that only just clears the operating threshold is noise-level, not a new anomaly.
            track.confirmed = track.confirmed or (sum(track.hits) >= self.k and track.peak >= self.min_peak)
            track.state = ('tracking' if track.observed else 'occluded') if track.confirmed else 'tentative'
        return [t.view() for t in self.tracks if t.confirmed] + ended

    def finish(self):
        for track in self.tracks:
            track.state, track.observed = 'ended', False
        return [t.view() for t in self.tracks if t.confirmed]
