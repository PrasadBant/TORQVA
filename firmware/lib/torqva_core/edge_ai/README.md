# Edge Neural AI (firmware module)

Acoustic-first neural anomaly detection that runs on the ESP32-S3. **Advisory and diagnostic only**: nothing in this module can command the motor, and no
motor, safety, command, RFID, OTA or authentication path reads its result (a unit test proves the actuator output is identical with a healthy and an
anomalous result).

| file | role |
|---|---|
| `edge_features.*` | feature extraction `edge_feat_v1` (22 features from a 1024-sample, 16 kHz window); twin of `backend/torqva/edge_ai/features.py` |
| `edge_model.*` + `edge_model_data.h` | INT8 fully connected runtime (Gemm + ReLU, INT32 accumulate, no library, no heap). `edge_model_data.h` is GENERATED |
| `edge_ai.*` | per-window orchestration: features, standardise, inference, per-speed-regime threshold, persistence and hysteresis |
| `edge_types.h` | `EdgeSnapshot`, the only thing the telemetry layer sees |
| `../../src/sensors/edge_ai_glue.*` | platform glue (compiled only with `-DTORQVA_EDGE_AI=1`): called from the existing microphone task, mutex-protected snapshot |

`edge_capture.*` is the bounded raw-capture engine for future physical dataset collection. It is OFF by default and armed only by an authenticated `cap_start` frame (the same
session, sequence and HMAC rules as the Wi-Fi staging frames; it needs no motor state). Bounds: at most 120 windows, one in every 2 to 20 acquired, 300 s. A window leaves the device
as 64 `capc` lines of 16 samples plus one `capw` line carrying a CRC-32; the host stores it only when every chunk is present and the CRC matches. At most one line per device step,
and only while the output queue is at most a third full, so acknowledgements, status and telemetry always find room. A capture is aborted if the session ends. Nothing here touches the drive.

Build profiles: `esp32s3_edge_ai`, `esp32s3_wireless_edge_ai`. Every existing profile is unchanged (the flag defaults off; the optional `edge` telemetry frame is only
emitted when `DeviceConfig.edge_supported` is set).

## Reproduce

```
cd backend
python -m torqva.edge_ai.pipeline            # train, export ONNX, INT8, evaluate; regenerates edge_model_data.h and artifacts/ea-0.1.0
python -m torqva.edge_ai.pipeline --source sim   # host-only simulation reference (ea-sim-0.1.0); never compiled into firmware
python -m torqva.edge_ai.golden              # regenerate firmware/test/test_edge_ai/golden.h
cd ../firmware
pio test -e native                           # all native tests including test_edge_ai
pio run -e edge_host                         # host harness used by backend parity tests
pio run -e esp32s3_edge_ai                   # ESP32-S3 target build (compile only; never flash from this workflow)
cd ../backend
python -m torqva.edge_ai.verify --build      # parity numbers + compile-time sizes -> artifacts/ea-0.1.0/verification.json
python -m pytest tests/test_torqva_edge_ai.py tests/test_torqva_edge_ai_parity.py tests/test_torqva_edge_ai_lifecycle.py -q
```

## What is and is not verified

Verified in software: feature parity with the Python reference (float32 vs float64, measured per feature), bit-identical INT32 accumulators, identical state
machine, the compiled ESP32-S3 image, the unchanged motor path. **Not measured, needs a bench:** inference and feature time on the chip, runtime heap/stack/PSRAM,
offline operation, behaviour with real sound, accuracy on the physical motor. The shipped model is trained on SYNTHETIC data only.
