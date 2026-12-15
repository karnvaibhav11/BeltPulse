"""Approximate, disconnected Grad-CAM regions in original-frame coordinates; not detector boxes."""
import math

import cv2
import numpy as np

from conveyorguard.inference import CROP_H, CROP_W


def window_geometry(width, height):
    def origin(size, crop):
        pad = max(0, (crop - size + 1) // 2)
        return (size + 2 * pad - crop) // 2 - pad
    return origin(width, CROP_W), origin(height, CROP_H)


def map_box(box, heatmap_shape, roi, frame_shape):
    """Invert the training center crop/reflect pad and resize, with exclusive x2/y2 bounds."""
    rx1, ry1, rx2, ry2 = roi
    ox, oy = window_geometry(rx2 - rx1, ry2 - ry1)
    h, w = heatmap_shape
    fh, fw = frame_shape[:2]
    x1 = max(rx1, 0, math.floor(rx1 + ox + box[0] * CROP_W / w))
    y1 = max(ry1, 0, math.floor(ry1 + oy + box[1] * CROP_H / h))
    x2 = min(rx2, fw, math.ceil(rx1 + ox + box[2] * CROP_W / w))
    y2 = min(ry2, fh, math.ceil(ry1 + oy + box[3] * CROP_H / h))
    return [x1, y1, x2, y2] if x2 > x1 and y2 > y1 else None


def appearance(frame, box):
    x1, y1, x2, y2 = box
    hist = cv2.calcHist([cv2.cvtColor(frame[y1:y2, x1:x2], cv2.COLOR_BGR2HSV)], [0, 1], None, [8, 4],
                        [0, 180, 0, 256]).flatten()
    return tuple(hist / max(hist.sum(), 1))


def regions(cam, frame, roi, score):
    h, w = cam.shape
    rx1, ry1, rx2, ry2 = roi
    ox, oy = window_geometry(rx2 - rx1, ry2 - ry1)
    # Reflected padding is not a second physical object.
    xs = ox + (np.arange(w) + .5) * CROP_W / w
    ys = oy + (np.arange(h) + .5) * CROP_H / h
    valid = ((ys[:, None] >= 0) & (ys[:, None] < ry2 - ry1) &
             (xs[None, :] >= 0) & (xs[None, :] < rx2 - rx1))
    mask = ((cam >= .6) & valid).astype(np.uint8)
    count, _, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    result = []
    for x, y, width, height, area in stats[1:count]:
        if area < 4:
            continue
        box = map_box([x, y, x + width, y + height], cam.shape, roi, frame.shape)
        if box is None:
            continue
        result.append({'bbox': box, 'score': score, 'appearance': appearance(frame, box),
                       'source': 'attention_region'})
    return sorted(result, key=lambda d: (d['bbox'][0], d['bbox'][1]))
