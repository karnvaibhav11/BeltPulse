(* DESIGN PSEUDOCODE ONLY -- not valid commissioned Unity Pro or Studio 5000 code.
   Same behavioral contract for both platforms. Translate with authorized controls engineer.
   Dedicated input words, receipt and status only. Never connect to machinery outputs. *)
(* In a cyclic task, take coherent snapshots of EventIn and HealthIn.
   Use approved timer and retentive state declarations. Vendor-specific implementations differ. *)
IF HealthCounterChanged THEN
    RefreshWatchdog := TRUE; (* conceptual, wire to verified timer *)
    LastHealthCounter := HealthCounter;
END_IF;
AIHealthy := WatchdogFresh AND PipelineHealthy;
IF NewCoherentEvent AND (EventSequence > LastProcessedSequence) THEN
    Result := 2;
    IF AIHealthy AND ValidSchema AND ValidCamera AND ValidAge AND ValidKind AND ValidConfidence THEN
        (* Set only the corresponding advisory alarm bit. *)
        LatchedAlarmMask := LatchedAlarmMask OR ValidatedAnomalyBit;
        Result := 1;
    END_IF;
    LastProcessedSequence := EventSequence;
    (* Publish coherent receipt with sequence and result. *)
END_IF;
(* Preserve latched alarm during loss of AI health. SCADA acknowledgment and
   field-verified alarm reset are separate, approved workflows; not implemented here. *)
