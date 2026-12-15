"""Wire mounted ConveyorGuard assets, the operator dashboard and the PLC simulator."""
import json
import os
from urllib.parse import urlsplit

from conveyorguard.inference import get_device
from .auth import Auth
from .master import Master
from .master_web import create_server
from .modelinfo import collect
from .runner import CctvRunner

DEFAULT_CLIP = 'boardcamera_iron_ore_7_wood_3.mp4'


def _file(path, label):
    if not path.is_file():
        raise ValueError(f'{label} not found: {path}')
    return path


def serve(args):
    root = args.conveyorguard.expanduser().resolve()
    models, reports = root / 'models', root / 'reports'
    selection = json.loads(_file(models / 'selection.json', 'ConveyorGuard selection').read_text())
    weights = (root / selection['weights']).resolve()
    if not weights.is_relative_to(models.resolve()):
        raise ValueError('ConveyorGuard classifier weights must be inside the mounted models directory')
    _file(weights, 'Trained ConveyorGuard classifier')
    roi_weights = _file(models / 'belt_roi.pt', 'Trained ConveyorGuard belt ROI')
    start = 0
    replay = args.camera is None and args.rtsp is None
    if args.camera is not None:
        source, label = args.camera, f'Live capture · camera {args.camera}'
    elif args.rtsp is not None:
        url = urlsplit(args.rtsp)
        if url.scheme != 'rtsp' or not url.hostname or url.username or url.password or url.query or url.fragment:
            raise ValueError('--rtsp requires an approved local RTSP address without credentials or tokens')
        source, label = args.rtsp, 'Live capture · RTSP'
    else:
        clip = args.video or root.parent / 'conveyorBeltTrainingData' / 'original-raw-videos' / DEFAULT_CLIP
        clip = _file(clip.expanduser().resolve(), 'CCTV recording')
        source, label = str(clip), f'Recorded CCTV · {clip.name}'
        start = args.start_frame if args.start_frame is not None else 0
    device = get_device()
    print(f'Loading trained ConveyorGuard models on {device}...', flush=True)
    info = collect(selection, weights, roi_weights, reports, str(device))
    with Master(selection['arch'], selection['threshold_on'], label, selection['threshold_off'], info,
                evidence_dir=args.evidence_dir) as master:
        master.runner = CctvRunner(master, selection, weights, roi_weights, device, source, start,
                                   args.stride, args.max_frames, replay)
        if replay:
            playback = _file(args.playback_video.expanduser().resolve(), 'Playback recording') if args.playback_video else clip
            master.runner.set_playback_source(playback)
        with create_server(master, args.port, reports / 'figures', bind=args.bind,
                           return_url=args.return_url, auth=Auth(args.auth_url),
                           public_origins=args.public_origin or
                           [o for o in os.environ.get('BELTPULSE_PUBLIC_ORIGINS', '').split(',') if o]) as http:
            print(f'BeltGuard AI: http://127.0.0.1:{http.server_port}', flush=True)
            try:
                http.serve_forever()
            except KeyboardInterrupt:
                pass
