# Third-party notices — Video Editor

Project-owned code is GPL-3.0-only (see LICENSE and COPYRIGHT.txt). Preserve
LICENSE-MIT.txt for previously MIT-licensed code. External dependencies are
installed separately and retain their own licenses and notices. No third-party
executables, installed packages or model weights are included.

This app uses Djinn Bin's core libraries; see the host's THIRD_PARTY_NOTICES.md.
Check applicable terms before redistributing downloaded dependencies or models.

## Additional dependencies and tools

- **FFmpeg** — FFmpeg contributors; binary license depends on build and linked libraries. [Upstream source / license](https://ffmpeg.org/legal.html).
- **imageio-ffmpeg** — ImageIO contributors. [Upstream source / license](https://github.com/imageio/imageio-ffmpeg).
- **libsndfile** — libsndfile contributors. [Upstream source / license](https://github.com/libsndfile/libsndfile).
- **numpy** — NumPy contributors. [Upstream source / license](https://numpy.org/doc/stable/license.html).
- **onnxruntime** — Microsoft and ONNX Runtime contributors. [Upstream source / license](https://github.com/microsoft/onnxruntime).
- **opencv-contrib-python** — OpenCV and opencv-python contributors. [Upstream source / license](https://pypi.org/project/opencv-contrib-python/).
- **rembg** — Daniel Gatis and rembg contributors. [Upstream source / license](https://github.com/danielgatis/rembg).
- **soundfile** — PySoundFile contributors. [Upstream source / license](https://github.com/bastibe/python-soundfile).

## Models and usage

Background removal models: U²-Net / U²-NetP and human segmentation (u2net_human_seg), obtained through rembg. [U²-Net upstream project](https://github.com/xuebinqin/U-2-Net) carries Apache-2.0; [rembg model sources and license cautions](https://github.com/danielgatis/rembg). The MIT license of rembg does not itself license the ONNX weights. Check the exact weight files and their model-specific terms before redistribution.
