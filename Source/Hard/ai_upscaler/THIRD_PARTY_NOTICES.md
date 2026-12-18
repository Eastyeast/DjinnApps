# Third-party notices — AI Upscaler

Project-owned code is GPL-3.0-only (see LICENSE and COPYRIGHT.txt). Preserve
LICENSE-MIT.txt for previously MIT-licensed code. External dependencies are
installed separately and retain their own licenses and notices. No third-party
executables, installed packages or model weights are included.

This app uses Djinn Bin's core libraries; see the host's THIRD_PARTY_NOTICES.md.
Check applicable terms before redistributing downloaded dependencies or models.

## Additional dependencies and tools

- **FFmpeg** — FFmpeg contributors; binary license depends on build and linked libraries. [Upstream source / license](https://ffmpeg.org/legal.html).
- **imageio-ffmpeg** — ImageIO contributors. [Upstream source / license](https://github.com/imageio/imageio-ffmpeg).
- **numpy** — NumPy contributors. [Upstream source / license](https://numpy.org/doc/stable/license.html).
- **opencv-contrib-python** — OpenCV and opencv-python contributors. [Upstream source / license](https://pypi.org/project/opencv-contrib-python/).

## Models and usage

FSRCNN x2/x3/x4: [Saafke/FSRCNN_Tensorflow](https://github.com/Saafke/FSRCNN_Tensorflow); ESPCN x2/x3/x4: [fannymonori/TF-ESPCN](https://github.com/fannymonori/TF-ESPCN). Both repositories carry Apache-2.0 licenses. Confirm the particular pretrained .pb files and training-data rights before redistribution.
