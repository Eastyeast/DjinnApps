# DjinnApps v1.1

[What changed in v1.1](CHANGELOG.md)

**Known issue** — YouTube may require sign-in verification and block downloads in Download Manager and YouTube to MP3.

A collection of 40 open-source apps for [Djinn Bin](https://github.com/Eastyeast/DjinnBin).

## Downloads

- **[Full collection (40 apps)](https://github.com/Eastyeast/DjinnApps/releases/download/v1.1/DjinnApps-v1.1.zip)** — Recommended for new installs. Includes the 25 updated apps and 15 unchanged apps.
- **[Updates only (25 apps)](https://github.com/Eastyeast/DjinnApps/releases/download/v1.1/DjinnApps-v1.1-updates.zip)** — For existing installations that only need the revised packages.

Both ZIPs contain ready-to-install `.djinn` files without a separate Source folder. GitHub also lists its automatic source archives below.

## How to install

1. [Download and set up Djinn Bin](https://github.com/Eastyeast/DjinnBin).
2. Extract either release ZIP or download individual `.djinn` files below.
3. Open Djinn Bin, press **+ Add app**, and select a file, multiple files, or a folder.
4. Review the requirements, add the app and follow any additional setup instructions.

Difficulty describes **how much installation and setup the app requires**, not how hard it is to use.
All apps use Djinn Bin and its Python 3.12 core runtime. Some apps need extra Python packages, external Python or pip, separate software or models; others do not. Models, third-party software and dependencies are downloaded separately; they are not bundled. Internet access is required for initial setup, dependency downloads and online features.

The requirements below are a summary of each app manifest; the Add app screen has the platform-specific instructions. Some Medium apps have no extra declared packages.

## Apps

### Easy (9)

No extra declared package or system setup.

| App | Description | Extra requirements | Source |
|---|---|---|---|
| [Calculator](https://raw.githubusercontent.com/Eastyeast/DjinnApps/main/Easy/Calculator.djinn) | A phone-style calculator with Undo and Redo. | None declared | [View](Source/Easy/Calculator) |
| [Clipboard History](https://raw.githubusercontent.com/Eastyeast/DjinnApps/main/Easy/clipboard_history.djinn) | Keep and reuse things you copied. | None declared | [View](Source/Easy/clipboard_history) |
| [Disk Usage](https://raw.githubusercontent.com/Eastyeast/DjinnApps/main/Easy/Disk_Usage.djinn) | See what is using your disk space. | None declared | [View](Source/Easy/Disk_Usage) |
| [Folder Merger](https://raw.githubusercontent.com/Eastyeast/DjinnApps/main/Easy/folder_merger.djinn) | Combine the contents of several folders into one. | None declared | [View](Source/Easy/folder_merger) |
| [Network Tools](https://raw.githubusercontent.com/Eastyeast/DjinnApps/main/Easy/Network_Tools.djinn) | Show your IP addresses, ping a host and test your internet speed. | None declared | [View](Source/Easy/Network_Tools) |
| [Notes](https://raw.githubusercontent.com/Eastyeast/DjinnApps/main/Easy/Notes.djinn) | Plain-text notes with colors, search and a drag-and-drop cork board. | None declared | [View](Source/Easy/Notes) |
| [Reverse Image Search](https://raw.githubusercontent.com/Eastyeast/DjinnApps/main/Easy/reverse_image_search.djinn) | Find a picture on Google, Yandex and TinEye. | None declared | [View](Source/Easy/reverse_image_search) |
| [Startup Manager](https://raw.githubusercontent.com/Eastyeast/DjinnApps/main/Easy/Startup%20Manager.djinn) | See the programs that start when you log in, and turn them on or off. Every change can be undone. | None declared | [View](Source/Easy/Startup%20Manager) |
| [Timer & Alarms](https://raw.githubusercontent.com/Eastyeast/DjinnApps/main/Easy/Timer_and_Alarms.djinn) | Countdown timer, stopwatch and alarms. They keep running after you switch tools. | None declared | [View](Source/Easy/Timer_and_Alarms) |

### Medium (19)

May install extra packages automatically or involve a more specialized setup.

| App | Description | Extra requirements | Source |
|---|---|---|---|
| [Batch Renamer](https://raw.githubusercontent.com/Eastyeast/DjinnApps/main/Medium/batch_renamer.djinn) | Rename many files at once. | None declared | [View](Source/Medium/batch_renamer) |
| [Calendar](https://raw.githubusercontent.com/Eastyeast/DjinnApps/main/Medium/calendar_tool.djinn) | Keep notes on calendar dates. | holidays | [View](Source/Medium/calendar_tool) |
| [Cleaner](https://raw.githubusercontent.com/Eastyeast/DjinnApps/main/Medium/cleaner.djinn) | Find and delete temporary and junk files. | None declared | [View](Source/Medium/cleaner) |
| [Download Manager](https://raw.githubusercontent.com/Eastyeast/DjinnApps/main/Medium/Download_Manager.djinn) | Queue downloads from links. Uses the internet. | yt-dlp[default]>=2026.12.12, nodejs-wheel-binaries (22–24), imageio-ffmpeg | [View](Source/Medium/Download_Manager) |
| [Duplicate Finder](https://raw.githubusercontent.com/Eastyeast/DjinnApps/main/Medium/Duplicate_Finder.djinn) | Find duplicate pictures and videos, and delete the ones you choose. | opencv-python-headless | [View](Source/Medium/Duplicate_Finder) |
| [GIF Maker](https://raw.githubusercontent.com/Eastyeast/DjinnApps/main/Medium/GIF_Maker.djinn) | Make a GIF from one video or GIF, or from several pictures. | opencv-python-headless | [View](Source/Medium/GIF_Maker) |
| [Image Editor](https://raw.githubusercontent.com/Eastyeast/DjinnApps/main/Medium/image_editor.djinn) | Paint, crop, adjust and layer pictures. | numpy, rembg, onnxruntime | [View](Source/Medium/image_editor) |
| [Metadata](https://raw.githubusercontent.com/Eastyeast/DjinnApps/main/Medium/metadata.djinn) | See what's hidden inside photos and videos, and save clean copies. | imageio-ffmpeg | [View](Source/Medium/metadata) |
| [OCR](https://raw.githubusercontent.com/Eastyeast/DjinnApps/main/Medium/OCR.djinn) | Read the text out of pictures, edit it, and save it as a .txt file. | rapidocr, onnxruntime | [View](Source/Medium/OCR) |
| [Password manager](https://raw.githubusercontent.com/Eastyeast/DjinnApps/main/Medium/Password_manager.djinn) | An encrypted vault for logins, with a password generator and encrypted backups. | cryptography | [View](Source/Medium/Password_manager) |
| [PyMixer](https://raw.githubusercontent.com/Eastyeast/DjinnApps/main/Medium/pymixer.djinn) | View 3D models and cut them with a plane. | numpy, pyvista, vtk | [View](Source/Medium/pymixer) |
| [Screen Record](https://raw.githubusercontent.com/Eastyeast/DjinnApps/main/Medium/screen_record.djinn) | Record your screen and desktop sound to MP4. | imageio-ffmpeg, numpy, soundcard, soundfile, mss | [View](Source/Medium/screen_record) |
| [Snipping Tool](https://raw.githubusercontent.com/Eastyeast/DjinnApps/main/Medium/snipping_tool.djinn) | Snip part of the screen and copy its text. | rapidocr-onnxruntime, python-xlib | [View](Source/Medium/snipping_tool) |
| [Social Downloader](https://raw.githubusercontent.com/Eastyeast/DjinnApps/main/Medium/Social%20Downloader.djinn) | Save the videos and pictures from Instagram and X (Twitter) links, or from a whole account page. | yt-dlp, gallery-dl, imageio-ffmpeg | [View](Source/Medium/Social%20Downloader) |
| [System Monitor](https://raw.githubusercontent.com/Eastyeast/DjinnApps/main/Medium/System%20Monitor.djinn) | Live CPU, memory, GPU, disk, network and temperature readings, plus a list of running programs. | psutil | [View](Source/Medium/System%20Monitor) |
| [Torrent Client](https://raw.githubusercontent.com/Eastyeast/DjinnApps/main/Medium/Torrent_Client.djinn) | Download and share torrents. Uses the internet, and uploads to others while seeding. | libtorrent | [View](Source/Medium/Torrent_Client) |
| [VOD Downloader](https://raw.githubusercontent.com/Eastyeast/DjinnApps/main/Medium/vod_downloader.djinn) | Download Kick and Twitch VODs and clips, and record live streams. | yt-dlp[default,curl-cffi], imageio-ffmpeg | [View](Source/Medium/vod_downloader) |
| [Webcam Viewer](https://raw.githubusercontent.com/Eastyeast/DjinnApps/main/Medium/webcam_viewer.djinn) | Live webcam preview with snapshots and video recording. | numpy, opencv-contrib-python<5 | [View](Source/Medium/webcam_viewer) |
| [YouTube to MP3](https://raw.githubusercontent.com/Eastyeast/DjinnApps/main/Medium/youtube_to_mp3.djinn) | Save the audio of YouTube videos or playlists as MP3. | yt-dlp[default], imageio-ffmpeg | [View](Source/Medium/youtube_to_mp3) |

### Hard (9)

Requires additional system software, helpers, browser setup or models.

| App | Description | Extra requirements | Source |
|---|---|---|---|
| [AI Upscaler](https://raw.githubusercontent.com/Eastyeast/DjinnApps/main/Hard/ai_upscaler.djinn) | Enlarge and clean up images with AI. | numpy, opencv-contrib-python<5; Upscaling models | [View](Source/Hard/ai_upscaler) |
| [Audio Denoiser](https://raw.githubusercontent.com/Eastyeast/DjinnApps/main/Hard/audio_denoiser.djinn) | Remove background noise from speech recordings. | numpy, sounddevice, imageio-ffmpeg; Denoising helper, PortAudio (Linux) | [View](Source/Hard/audio_denoiser) |
| [Audio Editor](https://raw.githubusercontent.com/Eastyeast/DjinnApps/main/Hard/audio_editor.djinn) | Record, cut, mix and clean up audio. | numpy, soundfile, soundcard, imageio-ffmpeg; Denoise helper | [View](Source/Hard/audio_editor) |
| [Background Remover](https://raw.githubusercontent.com/Eastyeast/DjinnApps/main/Hard/bg_remover.djinn) | Remove the background from images, GIFs and videos. | numpy, opencv-contrib-python<5, rembg, onnxruntime, imageio-ffmpeg; Background removal model | [View](Source/Hard/bg_remover) |
| [Converter](https://raw.githubusercontent.com/Eastyeast/DjinnApps/main/Hard/converter.djinn) | Convert images, audio, video and ebooks. | imageio-ffmpeg; Calibre (only for ebooks) | [View](Source/Hard/converter) |
| [Speech to Text](https://raw.githubusercontent.com/Eastyeast/DjinnApps/main/Hard/Speech%20to%20Text.djinn) | Turn speech in audio or video files into subtitles (.srt, .vtt) and a text transcript. Works offline. | faster-whisper, imageio-ffmpeg; Whisper models | [View](Source/Hard/Speech%20to%20Text) |
| [Video Editor](https://raw.githubusercontent.com/Eastyeast/DjinnApps/main/Hard/video_editor.djinn) | Edit video and audio on a timeline. | numpy, opencv-contrib-python<5, soundfile, rembg, onnxruntime, imageio-ffmpeg; Background removal model | [View](Source/Hard/video_editor) |
| [Video Trimmer](https://raw.githubusercontent.com/Eastyeast/DjinnApps/main/Hard/video_trimmer.djinn) | Trim videos precisely or copy streams at keyframes. | numpy, opencv-contrib-python<5, rembg>=2.0.94, onnxruntime, imageio-ffmpeg; Background removal model | [View](Source/Hard/video_trimmer) |
| [Website Capture](https://raw.githubusercontent.com/Eastyeast/DjinnApps/main/Hard/website_capture.djinn) | Save web pages as PNG, JPG or PDF. | playwright; Capture browser, Browser libraries (Linux) | [View](Source/Hard/website_capture) |

### Games (3)

| App | Description | Extra requirements | Source |
|---|---|---|---|
| [Djinn Pin](https://raw.githubusercontent.com/Eastyeast/DjinnApps/main/games/DjinnPin.djinn) | Climb 100 palace floors with three launches per run, six bonus tables and upgrades. Tested on Linux. Windows untested. | pygame 2.6.1 | [View](Source/games/DjinnPin) |
| [Djinn Solitaire](https://raw.githubusercontent.com/Eastyeast/DjinnApps/main/games/DjinnSolitaire.djinn) | Play Klondike with one or three cards per draw, saved progress and harp sounds. | pygame 2.6.1 | [View](Source/games/DjinnSolitaire) |
| [Slimeberg](https://raw.githubusercontent.com/Eastyeast/DjinnApps/main/games/Slimeberg.djinn) | Pour and stretch slime, build obstacle courses and fill goal cups. | None declared | [View](Source/games/Slimeberg) |

## Source and licensing

Every `.djinn` contains the app source, manifest, license and notices. The [Source](Source/) directory mirrors the exact contents of the distributed archives so code can be inspected without unpacking the files.

Project-owned apps are licensed under [GPL-3.0-only](LICENSE). Djinn Pin uses the [MIT license](Source/games/DjinnPin/LICENSE). Djinn Solitaire uses the [MIT license](Source/games/DjinnSolitaire/LICENSE). Slimeberg’s Python code uses the [MIT license](Source/games/Slimeberg/LICENSE). Existing MIT notices are retained inside the relevant apps. See [third-party notices](THIRD_PARTY_NOTICES.md) and each app’s notices for upstream software, downloaded components and restrictions.

Only install apps you trust. Respect third-party content rights and service terms when using download tools.

## Related repositories

- [DjinnBin](https://github.com/Eastyeast/DjinnBin)
- [DjinnTemplate](https://github.com/Eastyeast/DjinnTemplate)
