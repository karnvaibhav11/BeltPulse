"""Dipka CHP site model: belt geometry, simulated camera placement and foreign-object position tracking."""
import json
import math

from beltpulse.config import ROOT


class Site:
    def __init__(self, belts, path=ROOT / 'config/dipka_site.json'):
        self.cfg = json.loads(path.read_text())
        self.belts = belts
        self.belt = belts[self.cfg['monitored_belt']]
        self.length = float(self.belt['length_xlsx_m'])
        self.speed = float(self.belt['speed_mps'])
        self.camera = next(c for c in self.cfg['cameras'] if c.get('footage'))
        self.fov = float(self.cfg['fov_along_belt_m'])
        step = self.cfg['zone_length_m']
        self.zones = [
            {'id': f'Z{i + 1}', 'start_m': start, 'end_m': min(start + step, self.length)}
            for i, start in enumerate(range(0, math.ceil(self.length), step))
        ]

    def zone(self, chainage):
        return next((z for z in self.zones if z['start_m'] <= chainage < z['end_m']), self.zones[-1])['id']

    def locate(self, box, roi):
        """Map an anomaly box in full-frame pixels to belt chainage and lateral position."""
        rx1, ry1, rx2, ry2 = roi
        cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
        u = min(max((cx - rx1) / max(rx2 - rx1, 1), 0), 1)
        v = min(max((cy - ry1) / max(ry2 - ry1, 1), 0), 1)
        offset = (0.5 - u) if self.cfg['image_downstream'] == 'left' else (u - 0.5)
        return round(self.camera['chainage_m'] + offset * self.fov, 2), round(v * 100)

    def describe(self):
        def spec(b):
            x = self.belts[b]
            return {k: x.get(k) for k in ('id', 'length_xlsx_m', 'speed_mps', 'capacity_tph', 'motor_kw',
                                          'motor_count', 'voltage', 'phase')}
        return {
            'plant': self.cfg['plant'], 'sources': self.cfg['sources'], 'assumptions': self.cfg['assumptions'],
            'belt': spec(self.belt['id']), 'zones': self.zones, 'cameras': self.cfg['cameras'],
            'camera': self.camera, 'fov_m': self.fov, 'plc': self.cfg['plc'],
            'routes': [{'name': r['name'], 'stages': [[spec(b) for b in stage] for stage in r['belts']]}
                       for r in self.cfg['routes']],
        }


class Track:
    """Where the latest foreign object is now: measured while in view, dead-reckoned at belt speed after."""

    def __init__(self, site, key, chainage, lateral, now_ns):
        self.site, self.key = site, key
        self.detected_m, self.lateral = chainage, lateral
        self.last_m, self.last_ns, self.detected_ns = chainage, now_ns, now_ns
        self.in_view = True

    def update(self, chainage, lateral, now_ns):
        self.last_m, self.lateral, self.last_ns, self.in_view = chainage, lateral, now_ns, True

    def lost(self):
        self.in_view = False

    def view(self, now_ns, rate=1.0):
        """`rate` is the playback speed: slowed footage covers belt distance at the same slowed pace."""
        moved = 0 if self.in_view else self.site.speed * rate * max(now_ns - self.last_ns, 0) / 1e9
        current = min(self.last_m + moved, self.site.length)
        remaining = self.site.length - current
        state = ('IN CAMERA VIEW' if self.in_view else
                 'AT HEAD PULLEY / DISCHARGED' if remaining <= 0 else 'ESTIMATED (DEAD RECKONING)')
        return {
            'key': self.key, 'state': state, 'detected_m': self.detected_m, 'current_m': round(current, 1),
            'zone': self.site.zone(current), 'detected_zone': self.site.zone(self.detected_m),
            'lateral_pct': self.lateral, 'to_head_m': round(remaining, 1),
            'eta_head_s': round(remaining / self.site.speed / rate, 1),
            'elapsed_s': round((now_ns - self.detected_ns) / 1e9, 1),
        }
