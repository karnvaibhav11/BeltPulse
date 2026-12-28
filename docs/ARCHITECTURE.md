# BeltPulse | System architecture and integration design

**Scope:** offline advisory-alarm engineering reference, not a commissioned control system. No automatic stop, restart, brake, interlock or safety output is implemented.

## Source baseline

- `Basicdetails(1).pdf`: A-7–A-14 rated speeds, capacities, widths and PDF lengths. `Conveyor Belts Details Dipka Area.xlsx`: 39 rows totaling 14,747 m; two CHP groups. Both length values for the A-series are retained in `config/conveyors.json`; no attempt to reconcile them. Use verified as-built geometry for engineering.
- `CoalFlowDiagramMechnelly(1).pdf`: coal routing, magnetic separators, bunker, weighers and loading stations. This is not the complete interlock matrix.
- `TwinTechnology(1).pdf`: Rockwell named as manufacturer; 16 sensor categories and existing alarm screens. CPU and exact protocol not established.
- `PLC DETAILS Dipka Area.pptx`, slides 2, 5–8, 11, 16–19: Schneider Modicon Quantum 140CPU67160 Hot Standby, documented version 7.0, Unity Pro XL, 140CRP31200 Ethernet I/O head, 140NOC78100 control-network module (Modbus TCP and EtherNet/IP capability), ConneXium switches, X80 remote I/O, thirteen nodes shown. Actual external service, failover endpoint and write permissions not confirmed.
- `LIST OF CAMERA DIPKA CHP.pdf`: 26 cameras at Silo 1/2; 6 along P1/Q1/R1, not a verified camera-to-belt mapping. `config/camera_inventory.json` retains location counts.
- MeritRLS screenshot: SCADA 2.11.5, released 13 July 2023; master RTU RLS V2.4.4, released 26 November 2022; standby version not available. Merit Technologies India Ltd. Rapid Loading System scope is not confirmed to include conveyor SCADA.

Candidate grouping only: Silo 1/2 Modbus, A-series Logix. The exact controller allocation and SCADA application must be confirmed. No source files or proprietary network maps are copied into the new package.

## Components and data flow

1. `conveyorguard/inference.py`: trained YOLO belt ROI (re-detected about once per second in real-time playback), selected ConveyorGuard classifier and Grad-CAM. The browser plays the original MP4 at the selected speed; `beltpulse/emulator/runner.py` indexes every frame's presentation time, seeks exactly, and analyses every 6th frame against the replay clock, holding the clock (and so the video) when inference falls behind rather than skipping frames. `foreground.py` proposes objects from colour novelty against a model of recent clean belt frames and keeps only those the trained classifier flags when each is pasted alone into a clean frame (a per-object score); Grad-CAM (`localization.py`, which inverts the trained center-crop/reflect-padding/resize transform) is only a labelled fallback and evidence heat map, because it peaks at object edges. `tracking.py` performs global one-to-one motion/appearance matching, k-of-n confirmation with a peak-score gate, first-seen timestamps and video-time occlusion expiry. The analysis runs 0.6 s ahead of the displayed video, and the dashboard interpolates each track's timestamped box trail at the video's current time (never across gaps over 0.3 s). No event depends on a previous anomaly's score clearing. This is not a trained object detector: object recall, boxes, counts and material subtype are not validated on annotated footage.
2. `beltpulse/domain.py`: typed event, freshness and confidence validation, integer encoding. The score is not a calibrated probability. The local monotonic timestamp begins at frame decode, not exposure.
3. `beltpulse/plc/gateway.py`: serialized writer, sequence, and SQLite journal; no blind replay, read-only reconciliation. The local runtime uses an in-memory journal. Durable storage and controller sequence recovery require separate deployment decisions.
4. `beltpulse/plc/modbus.py` and `mock.py`: loopback FC03/FC16, watchdog, and latched application receipt. Optional lab adapters are not connected by the dashboard. The independent SCADA read uses FC03.
5. `beltpulse/emulator/master.py` associates each confirmed track with a session-unique UID, sequential anomaly ID, video SHA-256, frame, video timestamp, box, frame classifier score, observed history and immutable per-region evidence. Images/initial metadata are persisted in a session-specific directory, and completed replay reports contain final histories. HTTP snapshots are copied under the state lock; cards append in registration order. One failed evidence capture is logged and marked on that event without stopping subsequent detections. No 50-event eviction applies. ACK does not clear the latch. Removal confirmations advance through the independent incident queue; the shared simulator alarm stays latched until the queue is empty. The HTTP dashboard does not write motor, stop or safety tags.

## Sequence

```mermaid
sequenceDiagram
 participant M as Model
 participant G as Gateway
 participant J as Journal
 participant P as PLC receiver
 participant S as SCADA
 G->>P: Heartbeat / health
 M->>G: Detection (local monotonic timestamp)
 G->>P: Read application receipt
 G->>J: Commit PENDING event
 G->>P: Write dedicated event block
 P->>P: Validate, latch advisory alarm
 P-->>G: Receipt sequence + result (polled)
 G->>J: Commit ACCEPTED / REJECTED
 P-->>S: Alarm mask + health
 Note over G,P: If response uncertain, retain UNCERTAIN; reconcile read-only
```

## Register contract

All offsets are zero-based relative to a dedicated per-belt base. Simulator bases are `(index-1)*32`; never use these as site addresses. Words are unsigned 16-bit. Sequence/heartbeat use two words high then low. The event block is written together; an actual PLC must verify coherent transfer before accepting, especially with standby switchover. See [the register contract](register_contract.csv). Result 0 = no receipt, 1 = accepted, 2 = rejected. Mask bits 0–6 correspond to anomaly codes 1–7; this dashboard generates code 1 (foreign material). Health status is separate from alarms. There is no Modbus reset path; removal confirmation clears the simulator state locally. A receipt is not an operator acknowledgment or stop confirmation.

## Latency and reliability

Proposed budget: capture/transmit 120 ms, inference 150 ms, validation 100 ms, gateway/PLC 150 ms, SCADA 250 ms = 770 ms. The dashboard measures decoded-frame inference through simulated SCADA readback and excludes the camera capture/transmit stage, real PLC scans and stopping time. Socket timeouts and receipt polling are not hard real-time guarantees. Measure throughput, false alarms, and latency distributions with representative concurrent live video before a pilot.

The dashboard heartbeats on scored frames; the 1 s PLC watchdog expires if frames stop. Alarm state is retained on health loss. A real health monitor must aggregate frame age, frozen feed, inference liveness and gateway health independently. Real PLCs must retain sequence/alarm state across approved failover/restart or explicitly reconcile. Never treat AI offline as safe.

## Implementation decisions

The simulator contract can be tested using only the Python standard library. The dashboard adds the pinned vision stack and uses trusted, read-only mounted models and footage. No production credentials or routes are included. For deployment, validate process isolation, capture queues, calibrated zone mapping, durable evidence retention, monitoring, and the OT integration boundary separately.

## Public technical API references

- PyModbus 3.11.4: https://pymodbus.readthedocs.io/en/v3.11.4/source/client.html
- pycomm3 LogixDriver: https://pycomm3.readthedocs.io/en/stable/usage/logixdriver.html
