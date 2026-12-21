# DjinnApps v1.2

All 40 packages target Djinn Bin v1.2. Update the launcher first.

- Editors and Snipping Tool keep recovery drafts during use. Image Editor finishes its pending write before the page closes.
- Link boxes, input lists and scan results can recover between visits. Recovered Cleaner results require a fresh scan before deletion.
- Download Manager stages unfinished transfers with its queue. Completed downloads stay in their destination.
- Games keep progress independently of session settings. Password manager never checkpoints an unlocked form.
- YouTube downloads remain unreliable in Download Manager and YouTube to MP3.

Switching apps keeps unfinished work available. On normal exit Djinn Bin clears recovery drafts, snips, pasted links, scan results, unpinned clipboard entries, unfinished Download Manager transfers and unsaved screen recordings. Save anything you want to keep before quitting. Existing drafts from older versions are subject to the same cleanup.

In **Settings → Sessions**, turn on **Remember previous sessions** to keep unfinished work between launches. For each app choose **Use global**, **Remember** or **Clear on exit**. Press **Save**. Recovery checkpoints are stored locally while you work. After a crash, reopen the affected app to recover its last checkpoint, even with session memory off.

Saved notes, exports, completed downloads, vaults, preferences, downloaded models, pinned clipboard items and game progress stay in place. Only one window can use a given installation at a time.

# DjinnApps v1.1

This release updates 25 of the 40 apps. The other 15 are unchanged.

## Highlights

- **Video Trimmer** now re-encodes by default to cut at the selected frames. The start frame is included and the end frame is excluded. Choose Fast copy for quicker, keyframe-based cuts. The timeline now accounts for the slider margins, and cuts can be one frame long.
- **Snipping Tool** goes straight to selection when you click New snip. Escape keeps the current image. Save previous snip lets you recover the last unsaved capture during the session. Djinn Bin installs the X11 clipboard dependency automatically.
- **Download Manager** accepts YouTube links without https://, skips duplicate title requests and retries existing failed links with Add & Start. One Clear button empties the input and queue and stops transfers while keeping downloaded files.
- **Games** now open in the Games category in Djinn Bin v1.1. Djinn Pin restarts immediately and Djinn Solitaire deals again without a confirmation. Slimeberg also moves to Games.

## Fewer interruptions

- Calculator, Clipboard History, Disk Usage, Network Tools, Timer & Alarms, Cleaner, Duplicate Finder and OCR now clear or reset without routine confirmation.
- GIF Maker, Image Editor, Audio Editor and Video Editor remove extra steps when replacing projects, starting over or adding multiple files. Folder Merger skips confirmation for copies that cannot overwrite existing files.
- Notes adds Resume draft. Password Manager can restore the last unsaved form as a new entry until you lock or leave the vault.
- Social Downloader, Torrent Client, Website Capture and YouTube to MP3 simplify clearing lists. Prompts for file deletion, overwrites and optional downloads remain.

## Known issue

YouTube required sign-in verification in our download tests. Download Manager and YouTube to MP3 display a warning. This release does not fix that restriction.

## Installation and testing

Extract the ZIP and use **+ Add app** in [Djinn Bin](https://github.com/Eastyeast/DjinnBin) to add the .djinn files you want. Keep your existing apps installed during the update.

All 25 updated packages passed the template validator and Linux startup and reopen checks. Windows and native Wayland were not tested.
