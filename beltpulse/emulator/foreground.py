"""Object candidates found by colour novelty and verified one by one by the trained classifier.

The classifier only scores whole frames, and its Grad-CAM peaks at object edges. Instead, a colour
model of recently *clean* belt frames proposes regions that look unlike the belt and material. Each
proposal is pasted alone into a recent clean frame and re-scored by the same trained classifier; it is
kept only if the classifier flags that object on its own. Its score is then a per-object score.
"""
import cv2
import numpy as np

BINS = 16
WIDTH = 320


def _quantize(image, box):
    x1, y1, x2, y2 = box
    crop = image[y1:y2, x1:x2]
    crop = cv2.resize(crop, (WIDTH, max(1, round(WIDTH * crop.shape[0] / crop.shape[1]))),
                      interpolation=cv2.INTER_AREA)
    q = cv2.cvtColor(cv2.GaussianBlur(crop, (5, 5), 0), cv2.COLOR_BGR2Lab).astype(np.int32) * BINS // 256
    return q[..., 0] * BINS * BINS + q[..., 1] * BINS + q[..., 2]


class CleanBeltModel:
    def __init__(self, *, decay=.99, floor=2e-4, min_updates=8, min_area=.003, max_candidates=6):
        if not 0 < decay <= 1 or not 0 < floor < 1 or min_updates < 1:
            raise ValueError('Invalid clean-belt model settings')
        self.decay, self.floor, self.min_updates = decay, floor, min_updates
        self.min_area, self.max_candidates = min_area, max_candidates
        self.hist = np.zeros(BINS ** 3)
        self.updates, self.reference = 0, None

    @property
    def ready(self):
        return self.updates >= self.min_updates

    def learn(self, frame, box):
        counts = np.bincount(_quantize(frame, box).ravel(), minlength=BINS ** 3)
        self.hist = self.hist * self.decay + counts / counts.sum()
        self.reference = frame.copy()
        self.updates += 1

    def candidates(self, frame, box):
        """Return novel regions as (bbox in frame coordinates, belt-sized mask)."""
        q = _quantize(frame, box)
        novel = (self.hist[q] / self.hist.sum() < self.floor).astype(np.uint8)
        novel = cv2.morphologyEx(novel, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
        novel = cv2.morphologyEx(novel, cv2.MORPH_CLOSE, np.ones((15, 15), np.uint8))
        count, labels, stats, _ = cv2.connectedComponentsWithStats(novel, connectivity=8)
        x1, y1, x2, y2 = box
        sx, sy = (x2 - x1) / q.shape[1], (y2 - y1) / q.shape[0]
        found = []
        for label in range(1, count):
            x, y, w, h, area = stats[label]
            if area >= self.min_area * q.size:
                found.append([x, y, x + w, y + h, labels == label])
        found = self._merge(found)
        found.sort(key=lambda c: -c[4].sum())
        result = []
        for x, y, xe, ye, mask in found[:self.max_candidates]:
            bbox = [x1 + int(x * sx), y1 + int(y * sy), min(x2, x1 + int(np.ceil(xe * sx))),
                    min(y2, y1 + int(np.ceil(ye * sy)))]
            full = cv2.resize(mask.astype(np.uint8), (x2 - x1, y2 - y1), interpolation=cv2.INTER_NEAREST)
            result.append((bbox, cv2.dilate(full, np.ones((9, 9), np.uint8))))
        return result

    @staticmethod
    def _merge(found):
        """Overlapping proposals are one physical object cut by a colour gap."""
        merged = True
        while merged:
            merged = False
            for i in range(len(found)):
                for j in range(i + 1, len(found)):
                    a, b = found[i], found[j]
                    if min(a[2], b[2]) > max(a[0], b[0]) and min(a[3], b[3]) > max(a[1], b[1]):
                        found[i] = [min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]),
                                    a[4] | b[4]]
                        del found[j]
                        merged = True
                        break
                if merged:
                    break
        return found

    def compose(self, frame, box, mask):
        """The belt from a clean frame, containing only the masked pixels from the current frame."""
        x1, y1, x2, y2 = box
        out = self.reference[y1:y2, x1:x2].copy()
        cv2.copyTo(frame[y1:y2, x1:x2], mask, out)
        return out


def _iou(a, b):
    area = max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(0, min(a[3], b[3]) - max(a[1], b[1]))
    return area / ((a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - area or 1)


def verified_objects(model, engine, frame, box, min_score, appearance, known=()):
    """Candidate objects the trained classifier flags when each is shown alone on a clean belt.

    `known` holds (predicted box, score) of objects already verified; a candidate continuing one of them
    keeps its score instead of being verified again.
    """
    if not model.ready or model.reference is None or model.reference.shape != frame.shape:
        return []
    result = []
    for bbox, mask in model.candidates(frame, box):
        score = next((s for b, s in known if _iou(bbox, b) >= .3), None)
        if score is None:
            score, _ = engine.score(model.compose(frame, box, mask))
        if score >= min_score:
            result.append({'bbox': bbox, 'score': score, 'appearance': appearance(frame, bbox),
                           'source': 'verified_object'})
    return sorted(result, key=lambda d: (d['bbox'][0], d['bbox'][1]))
