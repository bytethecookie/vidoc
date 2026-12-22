# Vendored models

`vidoc/models/` holds the small files vidoc ships so that a build needs no network. Nothing
here is downloaded at runtime; `vidoc/reframe.py` checks the hash before loading anything and
refuses the file if it does not match.

## face_detection_yunet_2023mar.onnx

| item | value |
|---|---|
| what it is | YuNet, a lightweight frontal+profile face detector used by smart reframing |
| size | 232,589 bytes |
| SHA-256 | `8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4` |
| licence | MIT (Copyright (c) 2020 Shiqi Yu) |
| upstream | OpenCV Zoo, `models/face_detection_yunet`, pinned commit `f12e12798e8314f7c074a6656816c048dcc95b7a` |
| fetched from | https://media.githubusercontent.com/media/opencv/opencv_zoo/f12e12798e8314f7c074a6656816c048dcc95b7a/models/face_detection_yunet/face_detection_yunet_2023mar.onnx |
| training code | https://github.com/ShiqiYu/libfacedetection.train (MIT) |

The model is inference-only weights, no source or training data is included. If the file is
missing or the hash does not match, vidoc logs a warning and smart framing falls back to the
motion-centroid tracker, so reframing still works (just less accurately for talking heads).

## tests/assets/face-synthetic.jpg

19 KB, 220x360. A synthetic portrait of a person who does not exist, generated locally for this
project (2026-11-09) with Z-Image-Turbo (Apache-2.0, Tongyi-MAI) via ComfyUI: 768x768, 9 steps,
seed 20261109, prompt "Studio portrait photograph of a fictional middle-aged woman with short
dark hair, front-facing, neutral relaxed expression, looking straight at the camera, soft even
lighting, plain light grey background, head and shoulders, sharp focus, photorealistic", then
cropped and resized. It depicts no real person and contains no third-party photograph. It is
distributed under this repository's licence and is used only by the reframing tests to prove the
detector finds a real-looking human face.
