"""Collects ConveyorGuard's measured evaluation artefacts for the model admin page. Missing files are omitted."""
import csv
import hashlib
import json
from datetime import datetime, timezone

FIGURES = ('roc_pr_test.png', 'confusion_{arch}.png', 'per_video.png', 'reliability.png', 'stress_auprc.png')


def _json(path):
    return json.loads(path.read_text()) if path.is_file() else None


def _csv(path):
    if not path.is_file():
        return []
    with path.open(newline='') as f:
        return [{k: _number(v) for k, v in row.items()} for row in csv.DictReader(f)]


def _number(value):
    try:
        return float(value) if value != '' else None
    except ValueError:
        return value


def _sha256(path):
    digest = hashlib.sha256()
    with path.open('rb') as f:
        for block in iter(lambda: f.read(1 << 20), b''):
            digest.update(block)
    return digest.hexdigest()


def collect(selection, weights, roi_weights, reports, device):
    arch = selection['arch']
    evaluated = _json(reports / 'eval_supervised.json') or {}
    benchmark = [
        {'arch': a, 'params_m': r.get('params_m'), 'latency_ms': r.get('latency_ms_b1'),
         'throughput': r.get('throughput_img_s'), 'train_min': r.get('train_minutes'), 'epochs': r.get('epochs'),
         'threshold': r.get('threshold'), **{k: r['test'].get(k) for k in (
             'auroc', 'auprc', 'recall', 'precision', 'f1', 'false_alarm_rate', 'ece')}}
        for a, r in evaluated.items()
    ]
    for name, key in (('PatchCore (one-class)', 'patchcore_test'), ('Fusion ConvNeXt OR PatchCore', 'fusion_test')):
        if key in selection:
            benchmark.append({'arch': name, **{k: selection[key].get(k) for k in (
                'auroc', 'auprc', 'recall', 'precision', 'f1', 'false_alarm_rate', 'ece')}})
    figures = [f.format(arch=arch) for f in FIGURES if (reports / 'figures' / f.format(arch=arch)).is_file()]
    return {
        'arch': arch, 'device': device, 'created': selection.get('created'), 'seed': selection.get('seed'),
        'weights': {
            'file': weights.name, 'size_mb': round(weights.stat().st_size / 1e6, 1) if weights.is_file() else None,
            'sha256': _sha256(weights) if weights.is_file() else None,
            'modified': datetime.fromtimestamp(weights.stat().st_mtime, timezone.utc).isoformat()
            if weights.is_file() else None,
        },
        'roi_weights': {'file': roi_weights.name, 'size_mb': round(roi_weights.stat().st_size / 1e6, 1)}
        if roi_weights.is_file() else None,
        'threshold_on': selection.get('threshold_on'), 'threshold_off': selection.get('threshold_off'),
        'debounce': selection.get('debounce'), 'preprocessing': selection.get('preprocessing'),
        'selection_rule': selection.get('selection_rule'),
        'test': selection.get('test_metrics'), 'test_ci': selection.get('test_ci'),
        'benchmark': benchmark,
        'per_video': _csv(reports / f'per_video_test_{arch}.csv'),
        'event_level': _csv(reports / f'event_level_test_{arch}.csv'),
        'stress': [r for r in _csv(reports / 'stress_test.csv') if r.get('arch') == arch],
        'roi': _json(reports / 'belt_roi.json'), 'audit': _json(reports / 'shortcut_audit.json'),
        'figures': figures,
    }
