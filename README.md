# BeltGuard AI

BeltGuard AI pairs the trained **ConveyorGuard** classifier and belt ROI detector with **BeltPulse**, a local PLC/SCADA simulator. Dipka P1 provides the demo geometry. The recorded CCTV is mapped to that belt for the demo; it is not Dipka footage. **No plant controller, automatic stop, or safety interlock is connected.**

## Real-time analysis needs a GPU: run natively on Apple silicon

The Docker image uses CPU PyTorch. On the Apple A18 Pro test machine, a frame took about 0.9 s in Docker (p50, CPU PyTorch) but about 40 ms for ROI plus classifier natively on the Metal (MPS) GPU. Run the demo natively; it is the only way the replay plays smoothly. See [Run without Docker](#run-without-docker). The Docker instructions below still work and analyse the same frames, but the video pauses for the model, so a replay takes several times longer.

## Run with Docker Compose

1. Copy `.env.example` to `.env`. Set the three asset paths to locations readable by Docker. The example uses the existing sibling ConveyorGuard and training-data folders.
2. Provide these trusted local assets:

   | Mount | Contents |
   | --- | --- |
   | `BELTGUARD_MODELS_DIR` | `selection.json`, its referenced classifier checkpoint (normally `best_classifier.pt`), and the trained `belt_roi.pt` |
   | `BELTGUARD_REPORTS_DIR` | ConveyorGuard evaluation JSON, CSV and `figures/`; an empty directory works if reports aren't available |
   | `BELTGUARD_VIDEO` | An authorized local CCTV recording |

   The example starts at frame `0`. Set `BELTGUARD_START_FRAME` to another valid frame to replay a segment.
   If the browser cannot play the recording's codec (for example HEVC in Chromium), create a browser-compatible copy without changing frames or timing, and set `BELTGUARD_PLAYBACK_VIDEO` to it:

   ```sh
   mkdir -p assets
   ffmpeg -i "$BELTGUARD_VIDEO" -map 0:v:0 -an -c:v libx264 -preset ultrafast -crf 20 \
     -pix_fmt yuv420p -fps_mode passthrough -movflags +faststart assets/replay-browser.mp4
   ```

   Here `BELTGUARD_VIDEO` must also be set in the shell, or replace `"$BELTGUARD_VIDEO"` with the actual recording path. Add `BELTGUARD_PLAYBACK_VIDEO=./assets/replay-browser.mp4` to `.env`. The model and evidence still use `BELTGUARD_VIDEO`; the copy is only used for display. Regenerate it when the input changes. The application rejects copies with mismatched frame rate, count or dimensions; those checks alone do not prove frame-by-frame correspondence.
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
"$CG/.venv/bin/python" -m beltpulse master --conveyorguard "$CG" \
  --video ../ConveyerBeltAnomaly/conveyorBeltTrainingData/original-raw-videos/boardcamera_iron_ore_7_wood_3.mp4 \
  --playback-video assets/replay-browser.mp4 --start-frame 2250
```

The startup log should say `Loading trained ConveyorGuard models on mps...` on Apple silicon. `--playback-video` is only needed when the browser can't play the recording's codec (see the ffmpeg command above).

`--conveyorguard` locates assets only; the app imports its bundled inference source. Use `--video /path/to/clip.mp4 --start-frame 0` for another recording; if needed, add `--playback-video /path/to/browser-copy.mp4`. A native run can use `--camera 0` or `--rtsp rtsp://camera-host/stream` for an authorized capture source without embedded credentials. These options do not configure a PLC connection.

When launching from AdvaitSI, pass `--return-url 'http://localhost:3000/demos/#cctv-intelligence'` to make the dashboard logo return to the CCTV Intelligence section. For Compose, set `BELTPULSE_RETURN_URL` to that URL in `.env` instead. When unset, the logo still opens the BeltPulse live monitor.

## Demonstrate an incident

1. **Live monitor** (`/`): start the replay. The video plays at the selected speed while the model scores frames, finds each flagged object, tracks it and registers it once. The sequential evidence feed keeps each anomaly ID (`ANM-001`, `ANM-002`, … restarting for every replay, in the order objects first appear), track ID, the time and frame the object was first seen, the time and frame of confirmation, tracking status and original evidence (annotated frame, heat map, and object crop).
2. **Acknowledge alarm** records operator receipt without clearing the latch or stopping the estimated object marker.
3. **Confirm found and removed** resolves the displayed incident and advances to the next unresolved incident. The shared simulated PLC latch clears only after all accepted incidents in the replay are resolved. It does not stop inference or delete evidence. This action records a simulated operator response; it does not edit the recording or verify physical removal.
4. **Model details** (`/model`) shows the deployed architecture, weights checksum, thresholds, evaluation results, and runtime timings. **PLC / SCADA** (`/plc`) shows the belt diagram, alarm readback, register map, and Modbus trace.

**Export report** downloads a JSON record including each region's observed bounding-box history. Native runs save immutable JPEGs and initial metadata under `assets/evidence/<session-id>/` (override with `--evidence-dir`); completed/stopped/error replays also save `run-<number>.json`. Compose uses a writable named `evidence` volume; `docker compose down` preserves it, `down -v` deletes it. Disk errors are surfaced per incident or as a report error, not reported as successful captures. Evidence is not evicted after 50 events. Saved files survive shutdown, but this dashboard does not reload prior sessions into the UI. Opening or refreshing the Live monitor while no replay is running clears the on-screen results of earlier replays (evidence cards, alarm latch, markers), and every new replay starts clean; a replay that is still running keeps its results through a refresh. Saved evidence files are never deleted or overwritten. A refresh by any visitor clears the shared view, so on a shared deployment avoid refreshing during someone else's review.

**How objects are found:** the trained classifier only scores whole frames, and its Grad-CAM peaks at object edges rather than on the object, so Grad-CAM boxes are offset. Boxes therefore come from a different, model-checked step. A colour model of recently *clean* belt frames (learned from frames the classifier scored clean, with a 3 s pre-roll before the start frame) proposes regions that look unlike the belt and material. Each proposal is pasted alone into a recent clean frame and re-scored by the same trained classifier. It is kept only if the classifier flags that object on its own, and that per-object score is shown on the card. Until the clean-belt model has enough frames, or when no proposal verifies, the system falls back to the approximate Grad-CAM attention region and labels it as such. An event needs a weighted 3 hits in the last 5 analysed frames (a hit on a classifier-verified object counts 1.5, so two such hits suffice; an attention-region hit counts 1) **and** a peak score of at least 0.5: scores that merely clear the 0.0164 operating threshold (about 0.02 on the empty belt at the end of the sample clip) are noise-level and do not create events.

**Limitations:** this is not a trained object detector and has no annotated validation. Boxes can include shadow or neighbouring belt pixels, touching objects can merge, the object colour must differ from the clean belt, and material subtype is not classified. The displayed count is the number of registered objects by this method, not ground truth. Accurate counting, boxes and subtype classification still require an object detector trained and validated on annotated footage. Prediction-based, one-to-one motion/appearance association keeps IDs across short gaps (0.75 s of video time, widened automatically when sampling is slower); ambiguous merged regions hide their boxes rather than invent a new object.

**Playback and sync:** the replay speed is chosen next to **Start replay**: **1×** (default) or **0.5×**. These labels are the demo's viewing speeds; they play the recording at 0.5 and 0.25 of its own speed, and `POST /api/start` accepts `{"speed": 0.5}` or `{"speed": 0.25}`. The browser plays the MP4 at that speed and the belt dead-reckoning slows with it. Every unresolved anomaly keeps a marker on the conveyor strip (measured while in camera view, then dead-reckoned at belt speed) until the operator confirms it removed. A replay analyses every 6th frame (`REPLAY_STEP`), the same frames at either speed and on any machine. **Frames are never skipped to keep up:** when inference is slower than playback, the replay clock holds and the video waits (the camera panel shows “Waiting for model”). `--stride N` multiplies the step and so analyses fewer frames. The clock follows the file's real presentation timestamps (the sample clip has variable frame timing, up to 90 ms away from frame number ÷ average FPS), and frame numbers come from a one-pass timestamp index. Seeking to the start frame decodes forward to the exact frame because OpenCV's HEVC seek is inexact. The belt ROI is re-detected every 12 analysed frames rather than every frame, since the camera is fixed. The analysis runs 0.6 s ahead of the video you see (a display buffer, like a delayed monitor feed), so each object's timestamped box trail already covers the frame on screen. The dashboard interpolates the trail at the video's current time, draws the box from the object's first appearance even though confirmation comes a few samples later, never bridges gaps over 0.3 s and hides a box 0.08 s after its last observation. Evidence cards keep the analysed frame and video timestamp. A live camera cannot wait, so live capture still analyses whatever frame is current.

Boxes are mapped through the inverse training center crop/reflect padding and resize, clipped to the original ROI/frame, and overlaid using the video's contained dimensions. Reflected pixels cannot create detections, and a missing belt ROI is not reused from an earlier frame. Video presentation timestamps are recorded when available, with an explicitly logged frame-index/FPS fallback. Local timing is not a site response guarantee. The 770 ms reference budget includes a camera capture/transmit allowance; replay timings do not measure that part.

## Repository and AdvaitSI integration

| Module | Responsibility |
| --- | --- |
| [`conveyorguard/inference.py`](conveyorguard/inference.py) | Inference-only extraction from ConveyorGuard: trained crop and normalization, classifier architectures, YOLO belt ROI, Grad-CAM and debounce. |
| [`beltpulse/emulator/`](beltpulse/emulator/) | CCTV runner, alarm tracking, evidence, site mapping, model metadata and three-page HTTP UI. |
| [`beltpulse/plc/`](beltpulse/plc/) | Event receipt, freshness gate, Modbus simulation and SCADA register contract. |
| [`config/dipka_site.json`](config/dipka_site.json) | Demo camera mapping, conveyor layout, and assumptions derived from the Dipka sample set. |

The checkout can be uploaded without the local `.env`, model weights, video, training datasets, or reports. Keep those assets in approved storage and review source/data sharing rights before publishing. The same Compose service can run alongside AdvaitSI later; preserve the asset mounts and loopback PLC boundary. The UI uses relative URLs, so it works at its own origin or under a path prefix such as `/beltpulse/` when the proxy strips the prefix.

### Advait theme and sign-in

The dashboard uses the Advait design language (dark by default, light via the header toggle; the choice is stored under the same `advait-theme` key as the Advait site). The **Live monitor** is open. **Model details** and **PLC / SCADA** show a sign-in screen until the visitor signs in with their Advait console account, the same accounts as MineIntelligence. The page verifies the console JWT against the Advait backend, so no separate user store exists.

| Setting | Purpose |
| --- | --- |
| `BELTPULSE_AUTH_URL` / `--auth-url` | Advait backend API base, for example `http://backend:4000/api`. BeltPulse calls `/auth/me`, `/auth/login` and `/auth/refresh` there. **Unset means Model details and PLC / SCADA stay locked** (fail closed). |
| `BELTPULSE_PUBLIC_ORIGINS` / `--public-origin` | Public origin(s) such as `https://advaitsi.com` allowed as `Host`/`Origin` when served behind the Advait proxy. Without this only `127.0.0.1`/`localhost` are accepted. |
| `BELTPULSE_RETURN_URL` / `--return-url` | Where the Advait logo returns to (the CCTV Intelligence section). |

Server-side, `/api/model`, `/api/figure/*` and `POST /api/reconcile` require a valid sign-in. For anonymous callers `/api/state` omits the PLC register map and gateway journal, and the latest alarm's Modbus trace, and `/api/site` omits PLC hardware. The Model and PLC *page shells* are public, but contain no data. The live monitor's own start/stop/acknowledge/remove actions are not gated: a public deployment has one shared replay, so any visitor can start or stop it. Put it behind your own gateway if that is not acceptable.

```sh
python -m unittest discover -s tests -v
```

The simulator and HTTP tests run without trained assets. See the [integration architecture](docs/ARCHITECTURE.md), [register contract](docs/register_contract.csv), and [commissioning checklist](docs/COMMISSIONING.md) for what would be required before a site pilot.

With the vision requirements installed, the same test command also checks inverse coordinate transforms, stale ROI rejection, and generated MP4s for single, sequential, simultaneous, differently sized and briefly occluded regions. These deterministic tests substitute known model outputs to validate plumbing and identity/evidence mapping; they do not measure trained-model detection accuracy. Tracker tests cover overlapping/merged regions and ID continuity separately.

Real-footage check (native Metal GPU, replay from frame 2250 of `boardcamera_iron_ore_7_wood_3.mp4`, every 6th frame): the classifier score is about 0 on the clean belt and about 1.0 for three wood pieces that cross the frame, at video times 20.3 s, 23.1 s and 25.2 s. The run registered exactly three anomalies, ANM-001 to ANM-003, at both playback speeds, and the same three with random inference stalls of up to 3 s added. This is one clip and a visual check, not a measured detection accuracy. `boardcamera_iron_ore_things_2.mp4` has not been re-checked with the verified-object method.
