import argparse
import os
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description='BeltGuard AI local dashboard and PLC simulator')
    parser.add_argument('command', choices=['master'], nargs='?', default='master')
    parser.add_argument('--port', type=int, default=8081)
    parser.add_argument('--bind', choices=['127.0.0.1', '0.0.0.0'], default='127.0.0.1',
                        help='Use 0.0.0.0 only inside a container with a loopback-published port')
    parser.add_argument('--conveyorguard', required=True, type=Path,
                        help='Assets directory containing models/ and optional reports/')
    parser.add_argument('--return-url', default=os.environ.get('BELTPULSE_RETURN_URL'),
                        help='AdvaitSI page opened by the dashboard logo')
    parser.add_argument('--auth-url', default=os.environ.get('BELTPULSE_AUTH_URL'),
                        help='Advait backend API base (e.g. http://backend:4000/api) whose console accounts '
                             'unlock Model details and PLC / SCADA')
    parser.add_argument('--public-origin', action='append', default=[],
                        help='Public https origin when served behind the Advait proxy (repeatable)')
    parser.add_argument('--evidence-dir', type=Path, default=Path('assets/evidence'),
                        help='Writable directory for session evidence and completed replay reports')
    source = parser.add_mutually_exclusive_group()
    source.add_argument('--video', type=Path)
    source.add_argument('--camera', type=int)
    source.add_argument('--rtsp', help='Approved local RTSP address without credentials or tokens')
    parser.add_argument('--playback-video', type=Path,
                        help='Browser-compatible copy of the recording with identical frames and timing')
    parser.add_argument('--start-frame', type=int)
    parser.add_argument('--stride', type=int, default=1,
                        help='Minimum interval in frames between inference samples; replay may skip more to stay real-time')
    parser.add_argument('--max-frames', type=int, help='Limit scored frames per replay')
    args = parser.parse_args()
    if args.stride < 1 or (args.max_frames is not None and args.max_frames < 1):
        parser.error('stride and max-frames must be positive')
    if args.start_frame is not None and (args.start_frame < 0 or args.camera is not None or args.rtsp is not None):
        parser.error('start-frame must be nonnegative and applies only to recordings')
    if args.camera is not None and args.camera < 0:
        parser.error('camera index must be nonnegative')
    if args.playback_video and (args.camera is not None or args.rtsp is not None):
        parser.error('playback-video applies only to recordings')
    try:
        from .emulator.application import serve

        serve(args)
    except (ValueError, KeyError, ImportError, OSError, RuntimeError) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    main()
