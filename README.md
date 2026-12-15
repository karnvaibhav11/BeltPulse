# BeltGuard AI

BeltGuard AI pairs the trained **ConveyorGuard** classifier and belt ROI detector with **BeltPulse**, a local PLC/SCADA simulator. Dipka P1 provides the demo geometry. The recorded CCTV is mapped to that belt for the demo; it is not Dipka footage. **No plant controller, automatic stop, or safety interlock is connected.**

## Run with Docker Compose

1. Copy `.env.example` to `.env`. Set the three asset paths to locations readable by Docker. The example uses the existing sibling ConveyorGuard and training-data folders.
2. Provide these trusted local assets:

   | Mount | Contents |
   | --- | --- |
   | `BELTGUARD_MODELS_DIR` | `selection.json`, its referenced classifier checkpoint (normally `best_classifier.pt`), and the trained `belt_roi.pt` |
   | `BELTGUARD_REPORTS_DIR` | ConveyorGuard evaluation JSON, CSV and `figures/`; an empty directory works if reports aren't available |
   | `BELTGUARD_VIDEO` | An authorized local CCTV recording |

   The example starts at frame `2250` of the wood-anomaly clip. Set `BELTGUARD_START_FRAME=0` or another valid frame for a different recording.
3. Run:

   ```sh
   docker compose up --build -d --wait
   ```

4. Open [http://127.0.0.1:8081](http://127.0.0.1:8081) and select **Start replay**. Use `docker compose down` to stop it. An existing native dashboard on port 8081 must be stopped before Compose starts.

The Linux image uses CPU PyTorch, runs as a non-root user, and receives assets through read-only mounts. Compose publishes the HTTP port only on `127.0.0.1`. The loopback PLC simulator port is not published. Do not expose this unauthenticated demo remotely.

## Run without Docker

Use Python 3.13 (the image and pinned requirements use this version). Install from [requirements.txt](requirements.txt) in a virtual environment, or use the existing ConveyorGuard environment:

```sh
CG=../ConveyerBeltAnomaly/ConveyorGuard
"$CG/.venv/bin/python" -m beltpulse master --conveyorguard "$CG"
```

`--conveyorguard` locates assets only; the app imports its bundled inference source. Use `--video /path/to/clip.mp4 --start-frame 0` for another recording. A native run can use `--camera 0` or `--rtsp rtsp://camera-host/stream` for an authorized capture source without embedded credentials. These options do not configure a PLC connection.

## Demonstrate an incident

1. **Live monitor** (`/`): start the replay. The model scores the camera frames and raises a simulated alarm after confirmation across multiple frames. Look for its zone, anomaly score, frame-to-SCADA latency and evidence (annotated frame, heat map, and belt crop).
2. **Acknowledge alarm** records operator receipt without clearing the latch or stopping the estimated object marker.
3. **Confirm found and removed** ends tracking and clears the simulated latch. The dashboard retains the original detection location, timestamps, and evidence. This action records a simulated operator response; it does not edit the recording or verify physical removal.
4. **Model details** (`/model`) shows the deployed architecture, weights checksum, thresholds, evaluation results, and runtime timings. **PLC / SCADA** (`/plc`) shows the belt diagram, alarm readback, register map, and Modbus trace.

**Export report** downloads a JSON record. Replay incidents and evidence are held in memory; export before stopping the dashboard. Timings are local measurements, not site response guarantees. The 770 ms reference budget includes a camera capture/transmit allowance; replay timings do not measure that part.

## Repository and AdvaitSI integration

| Module | Responsibility |
| --- | --- |
| [`conveyorguard/inference.py`](conveyorguard/inference.py) | Inference-only extraction from ConveyorGuard: trained crop and normalization, classifier architectures, YOLO belt ROI, Grad-CAM and debounce. |
| [`beltpulse/emulator/`](beltpulse/emulator/) | CCTV runner, alarm tracking, evidence, site mapping, model metadata and three-page HTTP UI. |
| [`beltpulse/plc/`](beltpulse/plc/) | Event receipt, freshness gate, Modbus simulation and SCADA register contract. |
| [`config/dipka_site.json`](config/dipka_site.json) | Demo camera mapping, conveyor layout, and assumptions derived from the Dipka sample set. |

The checkout can be uploaded without the local `.env`, model weights, video, training datasets, or reports. Keep those assets in approved storage and review source/data sharing rights before publishing. The same Compose service can run alongside AdvaitSI later; preserve the asset mounts and loopback PLC boundary. For integration, consume the existing JSON endpoints `/api/state`, `/api/model`, `/api/site` and `/api/report`; operator actions are separate local-only POST endpoints. The UI currently uses absolute paths and is meant to run at its own origin. Serving it under an AdvaitSI path or exposing it through an authenticated gateway is a separate integration step.

```sh
python -m unittest discover -s tests -v
```

The simulator and HTTP tests run without trained assets. See the [integration architecture](docs/ARCHITECTURE.md), [register contract](docs/register_contract.csv), and [commissioning checklist](docs/COMMISSIONING.md) for what would be required before a site pilot.
