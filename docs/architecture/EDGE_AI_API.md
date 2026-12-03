# Edge Neural AI: API contract

Read-only and advisory, except the bounded capture control below. Base path `/api/torqva/edge-ai`, bearer token, role `viewer` or above. There is no command, deployment, training or activation endpoint.
Every route answers HTTP 200 with `available: false` and a `reason` when Edge AI cannot answer, so a page never needs error handling for "Edge AI is down".

## Vocabulary (identical in firmware, telemetry, backend and UI)

| state_code | state | meaning |
|---|---|---|
| 0 | UNAVAILABLE | no usable result (see quality) |
| 1 | NOT_RUNNING | motor stopped or below 150 RPM: the model abstains. **Not** a healthy result |
| 2 | NORMAL | sound matches the healthy reference for this speed |
| 3 | SUSPECT | one window above the reference, not yet persistent |
| 4 | ANOMALY | at least 4 consecutive windows above the reference |

`quality`: `OK | NO_SIGNAL | CLIPPED | NO_SPEED_CONTEXT | MOTOR_STOPPED | BAD_FEATURES`.
`severity`: 0 none, 1 mild (1-2x reference), 2 moderate (2-4x), 3 strong (>=4x).
`edge_anomaly_score` is the **normalised** score (reconstruction error divided by the healthy reference of the current speed regime): `>= 1.0` means unfamiliar sound.
It is **not a fault probability**. Never label it as one, never show a percentage, never say "fault detected".

`execution_source` is the single most important label:

| value | meaning | how to word it |
|---|---|---|
| `esp32s3` | produced ON the physical board, reported over the authenticated link | "Running on the ESP32-S3" |
| `host_firmware_c` | the firmware's C code ran on the host (device simulation mode) | "Firmware code on the host (not the ESP32-S3)" |
| `host_python` | the INT8 model ran on the laptop | "Host model (laptop)" |
| `simulated_input` | host model on a window synthesised from simulator state or a synthetic scenario | "Simulated input, host model" |
| `unavailable` | nothing ran | "Not available" |

Never show host or simulated results with an ESP32 label. Never claim physical deployment unless `physically_deployed_versions` contains the model.

## Endpoints

### GET /overview?mode=PHYSICAL|SIMULATION
`{available, mode, execution_source, advisory, label, reading, reason?}`; `reading` (when available):
`edge_ai_available, edge_ai_valid, edge_model_version, edge_feature_version, edge_anomaly_score, edge_anomaly_threshold (raw), edge_anomaly_state, edge_state_code,
edge_severity, edge_mse, edge_speed_bin, edge_inference_ms, edge_feature_ms, edge_max_total_ms (physical only), edge_window_timestamp, edge_input_quality,
edge_dropped_windows, edge_rpm, edge_execution_source, stale (physical), band_db[14] and features{} (simulation only)`.

### GET /evidence?mode=
Compact record for the eight intelligence pages:
`{available, mode, advisory:true, source, state, state_code, score, severity, quality, model_version, rpm, statement, label, stage, limitations[], corroboration{open_incidents[{signature,title,severity}], note}}`.
`statement` is ready-made, restrained wording; show it verbatim.

### GET /history?mode=&n=
`{available, mode, execution_source, time_unit, rows:[{t, score, state, state_code, threshold, rpm, quality}]}`. `t` is unix seconds (physical) or simulated seconds.

### GET /signal?mode=
Simulation: `{available, origin:"SIMULATED", waveform_label, sample_rate_hz:16000, waveform[512] (every 2nd sample), waveform_step:2, spectrum_db[512], bin_hz:15.625,
band_db[14], band_edges_hz[15], features{22 named values}, clipping}`. The waveform is synthesised from the simulator's acoustic summary: show `waveform_label`.
Physical: `{available, origin:"PHYSICAL_SUMMARY", waveform:null, waveform_label, summary{rms,dbfs,peak,crest_factor,dominant_hz,spectral_centroid_hz,band_low_pct,band_mid_pct,band_high_pct,clipping}, relative_level_note}`.
**No raw samples leave the device, so never draw a waveform, spectrogram or FFT in physical mode.** Show the summary and the three band shares only.

### GET /models
`{available, models:[summary], device_model_version, physically_deployed_versions[], dataset_manifest, advisory}`; `summary` =
`{version, feature_version, stage, architecture{type,dims,parameters,fp32_bytes,int8_artifact_bytes,operators}, dataset_origin, status{trained_on,physically_calibrated,physically_deployed,firmware_integrated,validated},
lifecycle[{stage,reached,note}], thresholds{int8[4],fp32[4],quantile,regimes_rpm[5]}, artifact_hashes, host_timing_ms_per_window}`.
Versions: `ea-0.1.0` (the model compiled into the firmware, trained on synthetic acoustic sessions) and `ea-sim-0.1.0` (host-only Simulation-mode reference, trained on simulator windows).
`lifecycle` stages in order: development_prototype, synthetic_trained, validated, exported_artifact, firmware_integrated, physically_deployed. Render `reached` and `note` as given.

### GET /models/{version}
Full metadata: the summary fields plus `training{epochs_run,best_val_loss,train_windows,val_windows,seed,wall_seconds,...}`, `training_curve[{epoch,train_loss,val_loss,lr}]`, `normalizer`, `scoring`,
`onnx{bytes,sha256,operators,max_abs_diff_vs_torch}`, `ort_int8_crosscheck`, `dataset{manifest,provenance}`, `examples{kind:{rpm,band_db[14],spectrum_db[512],features[22]}}`,
`healthy_signature{bin:{rpm_range[2],band_db_mean[14],band_db_std[14],windows}}`, `integrity_notes[]`, `artifacts{}`, and (for `ea-0.1.0`) `verification{parity_python_vs_firmware_c{features{windows,max_abs_overall,max_rel_overall,per_feature},model{vectors,accumulators_bit_identical,max_rel_mse_diff},state_machine{windows,state_mismatches}}, firmware_builds{baseline{static_ram_bytes,flash_bytes,...},edge_ai{...},added_static_ram_bytes,added_flash_bytes,note}, not_measured[]}` : host parity and COMPILE-TIME linker figures only; show `not_measured` as the list of what still needs a physical bench.

### GET /evaluation/{version}
`{available, version, origin, splits:{<split>:{methods, quantization, sessions, windows, origin, frozen_spec_sha256, words_sha256}}}`. Splits: `test_main`, `test_shift` (synthetic) or `sim_test` (simulator).
`methods[name]`: `overall{n_windows,n_fault,n_healthy,auroc,average_precision,precision,recall,f1,specificity,false_positive_rate,false_negative_rate,confusion{tp,fp,fn,tn}}`,
`by_fault{kind:{auroc,recall,n_fault}}`, `by_severity{"0.25":{...}}`, `sessions{healthy_sessions,healthy_false_alarm_sessions,nuisance{kind:{sessions,alarm_sessions,usable_windows,windows}},onset{sessions,detected,median_delay_windows,median_delay_s,false_before_onset}}`,
`nuisance_windows{kind:{nuisance_windows,scored,abstained,window_alarm_rate_among_scored}}`, `acoustically_silent_faults{kind:{windows,alarm_rate}}` (simulator only), and for some methods `roc{fpr[],tpr[]}`, `pr{recall[],precision[]}`.
Method names: `fixed_threshold` (single global level/crest limit), `regime_level_crest` (speed-aware level and crest), `statistical_acoustic` (per-regime Mahalanobis on the same 22 features), `vibration_statistical`,
`context_electrical_thermal`, `neural_fp32`, `neural_int8`, `fusion_acoustic_vibration`, `fusion_multisensor`. Vibration, current and temperature inputs are SYNTHETIC in these evaluations.
`quantization`: `{windows,spearman_rank_correlation,mean_abs_norm_score_diff,median_relative_score_diff,decision_agreement,auroc_fp32,auroc_int8,f1_*,precision_*,recall_*,false_positive_rate_*}`.
Always display `origin` and the sample counts. Never present synthetic or simulated accuracy as accuracy on the real motor.

### GET /datasets
`{available, audit{sessions,physical,simulation,with_acoustic_columns,acoustic_summary_physical,acoustic_summary_simulation,with_raw_audio,suitable_for_acoustic_training,rows_total,notes[]}, manifest, future_physical_collection}`.

### GET /scenarios, GET /scenarios/{id}
List: `{scenarios:[{id,title,note}], origin:"synthetic", execution_source:"simulated_input", label}`.
Run: `{available,id,title,note,execution_source,origin,model_version,series:[{i,rpm,score,state,quality,severity,vib_rms_g,fault_present,nuisance}],examples[{i,band_db,quality}],ground_truth_note}`.
`fault_present` and `nuisance` are hidden labels, usable only to shade the chart; they are never a model input. Scenario ids: healthy_steady, speed_change, imbalance_like, gradual_degradation,
background_noise, clipping, missing_microphone, conflicting_evidence, unfamiliar_conditions.

### Bounded raw acoustic capture (the only write path in this router; admin role; device side needs an authenticated session, no motor state)
Raw audio is never streamed continuously. A capture exists only after `POST /capture/start`, is bounded three times (API, host assembler, device) and ends by itself.

| endpoint | role | meaning |
|---|---|---|
| `POST /capture/start` `{windows 1..120, every 2..20, capture_id? [A-Za-z0-9]{1,12}}` | admin | arms the device (HMAC-signed `cap_start` over the live session); the device acknowledges asynchronously |
| `POST /capture/stop` | admin | signed `cap_stop`; the device ends with a `cancelled` status |
| `GET /capture/status` | viewer | `{state: idle|armed|running|done|cancelled|aborted|abandoned|refused, why, requested, device{sample_rate_hz,bits,window_samples,...}, counters{windows_ok,crc_failed,incomplete,out_of_order_chunks,device_skipped_busy,foreign_frames,chunks}, device_ack, limits}` |
| `GET /capture/sessions` | viewer | manifests of finished captures (always `qualification: "unverified"`) |

Limits: at most 120 windows, at most one window per 2 acquired (up to 1 in 20), 300 s device ceiling, 330 s host ceiling. A window is stored only when all 64 chunks arrived in order and its CRC-32 matches.
A refused request (wrong session, bad MAC, busy, bad parameters) leaves nothing behind. The saved session (`windows.i32` raw 24-bit-aligned words, `rpm.npy`, `device_ts_ms.npy`, `manifest.json` with checksum, sampling metadata and integrity counters) is an UNVERIFIED capture; promotion needs operator evidence (`lifecycle.qualify_session`).

Device wire format (all lines < 320 characters; shared sequence numbers with telemetry): `caps` status `{st: started|done|cancelled|aborted, n, ev, fs, bits, win, sent, skip, why}`, `capc` chunk `{w, c, nc:64, d: 96 hex = 16 samples x 24 bit LE}`,
`capw` window end `{w, ws, rpm, rv, n:1024, nc:64, crc: zlib CRC-32 of the 3072 payload bytes, fs, sk}`. At most one capture line per device step, and only while the output queue is at most a third full.

## Telemetry from the device (optional frame, firmware built with `TORQVA_EDGE_AI`)
`{"t":"edge","seq","ts","ok","st","q","sev","bin","sc","mse","th","rpm","fus","ius","mx","drop","n","wts","mv","fv"}`; the bridge snapshot exposes it as `edge` with `execution_source` derived from the link.
