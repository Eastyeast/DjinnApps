# Third-party notices — DjinnApps

Project-owned apps are GPL-3.0-only (see LICENSE and COPYRIGHT.txt). Preserve
the MIT notices included in the individual apps. Dependencies, executables and
model weights are not bundled; they are installed separately and retain their
own licenses and notices. Check the terms of the exact versions before
redistributing them.

See Djinn Bin's THIRD_PARTY_NOTICES.md for core runtime credits. App-specific
credits are also included inside each .djinn file.

## Upstream projects

- **Calibre** — Kovid Goyal and calibre contributors. [Upstream source / license](https://calibre-ebook.com/about). Used or referenced by: Converter.
- **Chromium** — Chromium contributors and third-party libraries. [Upstream source / license](https://chromium.googlesource.com/chromium/src/+/main/LICENSE). Used or referenced by: Website Capture.
- **cryptography** — PyCA cryptography contributors. [Upstream source / license](https://cryptography.io/en/latest/license/). Used or referenced by: Password manager.
- **ctranslate2** — OpenNMT / CTranslate2 contributors. [Upstream source / license](https://github.com/OpenNMT/CTranslate2). Used or referenced by: Speech to Text.
- **curl-cffi** — curl_cffi and curl contributors. [Upstream source / license](https://github.com/lexiforest/curl_cffi). Used or referenced by: VOD Downloader.
- **DeepFilterNet** — DeepFilterNet authors; release v0.5.6. [Upstream source / license](https://github.com/Rikorose/DeepFilterNet/releases/tag/v0.5.6). Used or referenced by: Audio Denoiser, Audio Editor.
- **faster-whisper** — SYSTRAN and faster-whisper contributors. [Upstream source / license](https://github.com/SYSTRAN/faster-whisper). Used or referenced by: Speech to Text.
- **FFmpeg** — FFmpeg contributors; binary license depends on build and linked libraries. [Upstream source / license](https://ffmpeg.org/legal.html). Used or referenced by: AI Upscaler, Audio Denoiser, Audio Editor, Background Remover, Batch Renamer, Calendar, Clipboard History, Converter, Download Manager, Folder Merger, Image Editor, Metadata, Screen Record, Social Downloader, Speech to Text, VOD Downloader, Video Editor, Video Trimmer, YouTube to MP3.
- **gallery-dl** — gallery-dl contributors. [Upstream source / license](https://github.com/mikf/gallery-dl). Used or referenced by: Social Downloader.
- **holidays** — Holidays contributors. [Upstream source / license](https://github.com/vacanza/holidays). Used or referenced by: Calendar.
- **imageio-ffmpeg** — ImageIO contributors. [Upstream source / license](https://github.com/imageio/imageio-ffmpeg). Used or referenced by: AI Upscaler, Audio Denoiser, Audio Editor, Background Remover, Batch Renamer, Calendar, Clipboard History, Converter, Download Manager, Folder Merger, Image Editor, Metadata, Screen Record, Social Downloader, Speech to Text, VOD Downloader, Video Editor, Video Trimmer, YouTube to MP3.
- **libsndfile** — libsndfile contributors. [Upstream source / license](https://github.com/libsndfile/libsndfile). Used or referenced by: Audio Editor, Screen Record, Video Editor.
- **libtorrent** — Arvid Norberg and libtorrent contributors. [Upstream source / license](https://www.libtorrent.org/). Used or referenced by: Torrent Client.
- **mss** — Python MSS contributors. [Upstream source / license](https://github.com/BoboTiG/python-mss). Used or referenced by: Screen Record.
- **numpy** — NumPy contributors. [Upstream source / license](https://numpy.org/doc/stable/license.html). Used or referenced by: AI Upscaler, Audio Denoiser, Audio Editor, Background Remover, Image Editor, PyMixer, Screen Record, Speech to Text, Video Editor, Video Trimmer, Webcam Viewer.
- **onnxruntime** — Microsoft and ONNX Runtime contributors. [Upstream source / license](https://github.com/microsoft/onnxruntime). Used or referenced by: Background Remover, Image Editor, OCR, Video Editor, Video Trimmer.
- **opencv-contrib-python** — OpenCV and opencv-python contributors. [Upstream source / license](https://pypi.org/project/opencv-contrib-python/). Used or referenced by: AI Upscaler, Background Remover, Video Editor, Video Trimmer, Webcam Viewer.
- **opencv-python** — OpenCV and opencv-python contributors. [Upstream source / license](https://opencv.org/license/). Used or referenced by: Image Editor.
- **opencv-python-headless** — OpenCV and opencv-python contributors. [Upstream source / license](https://pypi.org/project/opencv-python-headless/). Used or referenced by: Duplicate Finder, GIF Maker.
- **playwright** — Microsoft and Playwright contributors. [Upstream source / license](https://github.com/microsoft/playwright-python). Used or referenced by: Website Capture.
- **PortAudio** — PortAudio contributors. [Upstream source / license](https://www.portaudio.com/license.html). Used or referenced by: Audio Denoiser.
- **psutil** — Giampaolo Rodola and psutil contributors. [Upstream source / license](https://github.com/giampaolo/psutil). Used or referenced by: System Monitor.
- **pyvista** — PyVista developers. [Upstream source / license](https://github.com/pyvista/pyvista). Used or referenced by: PyMixer.
- **rapidocr** — RapidAI / RapidOCR contributors. [Upstream source / license](https://github.com/RapidAI/RapidOCR). Used or referenced by: OCR.
- **rapidocr-onnxruntime** — RapidAI / RapidOCR contributors. [Upstream source / license](https://pypi.org/project/rapidocr-onnxruntime/). Used or referenced by: Snipping Tool.
- **rembg** — Daniel Gatis and rembg contributors. [Upstream source / license](https://github.com/danielgatis/rembg). Used or referenced by: Background Remover, Image Editor, Video Editor, Video Trimmer.
- **soundcard** — SoundCard contributors. [Upstream source / license](https://github.com/bastibe/SoundCard). Used or referenced by: Audio Editor, Screen Record.
- **sounddevice** — Matthias Geier and sounddevice contributors. [Upstream source / license](https://github.com/spatialaudio/python-sounddevice). Used or referenced by: Audio Denoiser.
- **soundfile** — PySoundFile contributors. [Upstream source / license](https://github.com/bastibe/python-soundfile). Used or referenced by: Audio Editor, Screen Record, Video Editor.
- **vtk** — Kitware and VTK contributors. [Upstream source / license](https://vtk.org/about/). Used or referenced by: PyMixer.
- **yt-dlp** — yt-dlp contributors. [Upstream source / license](https://github.com/yt-dlp/yt-dlp#license). Used or referenced by: Download Manager, Social Downloader, VOD Downloader, YouTube to MP3.

## Model acknowledgements

RapidOCR uses OCR models derived from PaddleOCR (Baidu and PaddleOCR contributors). [Upstream model attribution and license statement](https://rapidai.github.io/RapidOCRDocs/main/en/model_licenses/) identifies Apache-2.0 for the current registered models. Check the applicable model notices for the installed version.

Whisper tiny/base/small/medium: OpenAI Whisper, converted by SYSTRAN. [OpenAI repository](https://github.com/openai/whisper); [tiny](https://huggingface.co/Systran/faster-whisper-tiny), [base](https://huggingface.co/Systran/faster-whisper-base), [small](https://huggingface.co/Systran/faster-whisper-small), [medium](https://huggingface.co/Systran/faster-whisper-medium). Refer to the applicable model cards and revision-specific terms.

FSRCNN x2/x3/x4: [Saafke/FSRCNN_Tensorflow](https://github.com/Saafke/FSRCNN_Tensorflow); ESPCN x2/x3/x4: [fannymonori/TF-ESPCN](https://github.com/fannymonori/TF-ESPCN). Both repositories carry Apache-2.0 licenses. Confirm the particular pretrained .pb files and training-data rights before redistribution.

The current [DeepFilterNet README](https://github.com/Rikorose/DeepFilterNet#license) states MIT or Apache-2.0 for code and model weights. The app uses release v0.5.6; see its release-specific license and dependency notices.

Background removal models: U²-Net / U²-NetP and human segmentation (u2net_human_seg), obtained through rembg. [U²-Net upstream project](https://github.com/xuebinqin/U-2-Net) carries Apache-2.0; [rembg model sources and license cautions](https://github.com/danielgatis/rembg). The MIT license of rembg does not itself license the ONNX weights. Check the exact weight files and their model-specific terms before redistribution.

## Online services

Use downloaded content and online services in accordance with copyright, privacy, applicable law and the service terms. Djinn Bin is not affiliated with or endorsed by third-party services.
