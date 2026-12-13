<p align="center">
  <img src="assets/banner.jpg" alt="KlipKit — Open Source Video Editor" width="760">
</p>

<h1 align="center">KlipKit</h1>

<p align="center">
  <strong>Built for Humans &amp; AI Agents &mdash; visual timeline UI + scriptable JSON/Python render engine, 100% offline.</strong><br>
  <strong>No Watermark</strong> &bull; <strong>2K / 4K / 8K Ready</strong> &bull; <strong>Custom FPS (24&ndash;60 fps)</strong> &bull; <strong>Auto GPU Acceleration</strong> &bull; <strong>MIT Licensed</strong>
</p>

<p align="center">
  <img alt="License: MIT" src="https://img.shields.io/badge/License-MIT-emerald.svg?style=flat-square&color=10b981">
  <img alt="Watermark: None" src="https://img.shields.io/badge/Watermark-Zero%20%2F%20Never-06b6d4.svg?style=flat-square">
  <img alt="Resolution: Up to 8K" src="https://img.shields.io/badge/Resolution-2K%20%2F%204K%20%2F%208K-3b82f6.svg?style=flat-square">
  <img alt="GPU: NVENC / QSV / AMF" src="https://img.shields.io/badge/GPU-NVENC%20%7C%20QSV%20%7C%20AMF-8b5cf6.svg?style=flat-square">
  <img alt="Transitions: 738 Built-in" src="https://img.shields.io/badge/Transitions-738%20MIT-ec4899.svg?style=flat-square">
  <img alt="Offline: 100%" src="https://img.shields.io/badge/Offline-100%25%20Local-64748b.svg?style=flat-square">
</p>

<p align="center">
  <a href="https://github.com/karib5/KlipKit/releases/latest">
    <img alt="Download Windows EXE" src="https://img.shields.io/badge/Download%20for%20Windows-Video%20Editor.exe%20(No%20Python%20Needed)-10b981?style=for-the-badge&logo=windows">
  </a>
</p>

> **Regular Windows users:** Download **`Video Editor.exe`** from the **[Latest Release](https://github.com/karib5/KlipKit/releases/latest)** and double-click to run — no Python setup needed.  
> **Downloaded the Source ZIP?** Double-click **`Start KlipKit.bat`** (or run `python videotool.py`).

---

## See KlipKit in Action (Video Showcase)

This showcase video was **cut, trimmed, merged, color-graded, transition-linked, split-screened, and exported inside KlipKit itself**:

<p align="center">
  <a href="assets/demo.mp4">
    <img src="assets/demo.gif" alt="KlipKit Demo Showcase (15 fps preview)" width="760">
  </a><br>
  <sub><strong><a href="assets/demo.mp4">Watch full 1280&times;720 @ 30 fps showcase video with audio (<code>assets/demo.mp4</code>, 6.7 MB)</a></strong></sub>
</p>

---

## How KlipKit Saves You Time & Runs So Fast

Most "free" editors either throttle exports, force slow software re-encoding for simple cuts, or choke on high-resolution timelines. KlipKit is engineered to get you from raw clips to final render in minutes:

- **Smart Copy (Instant Lossless Cuts & Joins):** When you trim, cut, or merge matching videos without filters, KlipKit keeps **100% of the original quality** and copies streams directly at disk speed — turning a 10-minute render into a few seconds.
- **Auto-Detected GPU Acceleration:** Automatically detects **NVIDIA NVENC**, **Intel Quick Sync (QSV)**, or **AMD AMF**, displays your exact GPU model in Export Settings, and offloads heavy `2K / 4K / 8K` encodes to your graphics card.
- **540p Proxy Preview:** Toggle Proxy mode when editing `4K` or `8K` footage so scrubbing stays silky-smooth while final exports still render from your full-resolution originals.
- **Auto-Ripple + Fit Timeline (`Shift+Z`):** Deleting or trimming clips automatically closes gaps across the timeline without manual dragging.
- **One-Click Platform Presets:** Export directly for **YouTube (`1080p` / `1440p`)**, **Shorts / Reels (`9:16`)**, or **Discord (`< 25 MB` auto-sized)** instead of guessing bitrates.
- **Zero-Worry Crash Safety:** Automatic **Auto-Save recovery** restores your project after unexpected shutdowns, and **Cancel Export** stops long renders cleanly anytime.

---

## Feature Walkthrough (By Segment)

### 1. Multi-Track Timeline, Cut/Merge, Markers & Dedicated Transitions Row
- Arrange stacked video, audio, text, and adjustment (`FX`) tracks freely, drop **Ruler Markers (`M`, `[` / `]`)** to jump between cue points, and edit transitions on their own **dedicated bottom Transitions row** without colliding with video cuts.

![KlipKit Workspace Overview](assets/ui-overview.png)

---

### 2. Zero Watermark + 2K / 4K / 8K + Custom FPS + Auto GPU Acceleration
- **Zero Watermark — Ever:** Every `MP4`, `MOV`, `MKV`, `GIF`, `MP3`, and `MPEG-2` export is 100% clean.
- **2K, 4K & 8K Editing:** Export up to **`1440p` (2K)**, **`2160p` (4K)**, or **`4320p` (8K)** with clear upscaling alerts if your source footage is smaller than your target canvas.
- **FPS Change Option (`24 / 25 / 30 / 50 / 60 fps`):** Mix clips recorded at different frame rates or lock a consistent output FPS cleanly.
- **Live GPU Detection:** Displays your exact hardware encoder (`NVIDIA GeForce RTX ...`, Intel, or AMD) when available, or falls back cleanly to CPU encoding.

![KlipKit Export 8K and GPU Acceleration](assets/ui-export.png)

---

### 3. Complete Sound Control System
- **Volume Boost (`0% – 300%`)** with per-clip **live audio waveforms** and draggable fade-in / fade-out handles
- **Stereo Balance** (`Left / Centre / Right`)
- **Pitch Shift (`-12` to `+12` semitones)** without changing playback speed
- **9-Preset Parametric Equalizer** (`Flat`, `Voice Clarity`, `Bass Boost`, `Treble Lift`, `Podcast`, `Warm`, `De-Boom`, `Radio`, `Night`)
- **Noise Removal (Denoise)** to clean up background fan/room hum
- **Auto Voice Ducking** to automatically lower background music whenever dialogue or voiceover plays
- **Detach Audio** onto its own independent audio track in one click

![KlipKit Sound Control System](assets/ui-audio.png)

---

### 4. 738 Built-In MIT Transitions
- Includes **738 deduplicated built-in transitions** across **15 categories** (`Basic & Fades`, `Wipes`, `Slides & Push`, `Circles & Radial`, `Blinds & Curtains`, `Zoom & Squeeze`, `Waves & Ripples`, `Glitch & Digital`, `Color Flash & Burn`, `Spin & Whip Pan`, `Geometric Tiles`, `Spirals & Vortex`, `Organic & Dissolve`, `Split & Barn Door`, and more) — all generated purely under the **MIT License**.

![KlipKit Transitions Browser](assets/ui-transitions.png)

---

### 5. Live Split Screen & 3D LUT Color Grading
- **Live Split Screen:** Combine 2, 3, or 4 videos side-by-side (`2 columns`, `3 columns`, `2 rows`, `Grid`) with per-cell pan & zoom directly on the preview stage.
- **Color Grading & `.cube` 3D LUTs:** Adjust brightness, contrast, saturation, warmth/temperature, vignette, or load custom `.cube` 3D LUTs on individual clips or **Adjustment Layers (`FX`)**.

![KlipKit Split Screen](assets/ui-splitscreen.png)

---

## How to Add More Assets (Packs, Transitions, LUTs & Music)

KlipKit automatically scans local folders on startup so you can expand your library offline without installing plugins:

### Step 1: Set Up FFmpeg (First Launch — 1 Click)
To keep this repository **100% pure MIT-licensed**, KlipKit does not bundle `ffmpeg.exe`:
1. Open **Menu &rarr; `Get FFmpeg & Extra Packs...`** (this also opens automatically on first launch if FFmpeg isn't found).
2. Click **`Download FFmpeg automatically`** to install a clean Windows FFmpeg build into `%LOCALAPPDATA%\VideoEditor\bin\ffmpeg.exe`, **or** click **`Pick ffmpeg.exe...`** to point to an existing `ffmpeg.exe` on your PC.

### Step 2: Add Custom Media, Audio, Stickers, LUTs & Extra Transitions
Create or drop files into the `Packs\` folder next to `videotool.py` (or `Video Editor.exe`):

```text
Packs\
└── My Custom Pack\
    ├── Media\
    │   └── Backgrounds\        # Stock videos & images (.mp4, .mov, .webm, .png, .jpg)
    ├── Audio\
    │   └── Sound Effects\      # Music & SFX (.mp3, .wav, .ogg, .m4a, .flac)
    ├── Elements\
    │   └── Stickers\           # Transparent overlays & stickers (.png, .gif, .webp, .mp4)
    └── Effects\
        ├── Film Looks\         # 3D LUT colour grades (.cube) & overlays (.png, .webm)
        └── Presets.json        # Optional JSON colour preset list
```

For **extra grayscale wipe transitions** (e.g. community GPLv3 packs), drop `.png`, `.pgm`, or `.webp` transition masks into:

```text
transitions\Extra Packs\<Pack Name>\
```

*(Direct download links for **OpenShot**, **Kdenlive**, and **Shotcut** transition packs are built right into **Menu &rarr; `Get FFmpeg & Extra Packs...`**.)*

### Step 3: Where to Find Free, Royalty-Free Assets Online

| Asset Type | Best Free Sources | Format to Use in KlipKit |
|---|---|---|
| **Extra Wipe Transitions** | [OpenShot Extra Transitions](https://github.com/OpenShot/openshot-qt/tree/develop/src/transitions/extra) / [Kdenlive Wipes](https://invent.kde.org/multimedia/kdenlive/-/tree/master/data/lumas) / [Shotcut Wipes](https://github.com/mltframework/shotcut) | `.png` / `.pgm` / `.webp` in `transitions\Extra Packs\` |
| **Stock Footage & B-Roll** | [Pexels Videos](https://www.pexels.com/videos/) &bull; [Pixabay Video](https://pixabay.com/videos/) &bull; [Mixkit](https://mixkit.co/free-stock-video/) | `.mp4` / `.mov` in `Packs\<Name>\Media\` |
| **Music & Sound Effects** | [Freesound](https://freesound.org/) &bull; [Pixabay Audio](https://pixabay.com/music/) &bull; [Mixkit SFX](https://mixkit.co/free-sound-effects/) | `.mp3` / `.wav` / `.ogg` in `Packs\<Name>\Audio\` |
| **3D LUTs (Color Grading)** | [FreshLUTs](https://freshluts.com/) &bull; [FixThePhoto Free LUTs](https://fixthephoto.com/free-luts) | `.cube` in `Packs\<Name>\Effects\` (or load per-clip) |
| **Stickers, Icons & Overlays** | [OpenGameArt](https://opengameart.org/) &bull; [Pixabay PNGs](https://pixabay.com/) | Transparent `.png` / `.webp` in `Packs\<Name>\Elements\` |

---

## Built for Both Humans & AI Agents

- **For Humans:** Drag-and-drop multi-track timeline, live split screen, 738 transitions, full Sound Control System, and 1-click GPU exports.
- **For AI & Automation:** Projects are plain JSON (`.vep`) backed by a local HTTP &amp; Python render engine (`videotool.do_export()`). AI coding agents and scripts can assemble multi-track timelines, transitions, color grades, and overlays programmatically — the showcase `assets/demo.mp4` above was edited and exported this way.

---

## Quick Start (From Source)

### Requirements
- **Windows 10 / 11**
- **Python 3.10+**
- **FFmpeg** (1-click auto-download inside KlipKit on first run, or available on `PATH`)

```powershell
git clone https://github.com/karib5/KlipKit.git
cd KlipKit
pip install -r requirements.txt
python videotool.py
```

### Build a Standalone `.exe` (Windows)
```powershell
pip install pyinstaller pillow pywebview
python -m PyInstaller --noconfirm --onefile --windowed --name "Video Editor" --icon icon.ico --add-data "icon.png;." --add-data "sample.jpg;." --exclude-module imageio_ffmpeg videotool.py
```

Run the built-in self-test anytime:

```powershell
python videotool.py --selftest
```

---

## Keyboard Shortcuts

| Shortcut | Action |
|---|---|
| `Space` | Play / Pause |
| `Ctrl+B` / `S` | Split clip at playhead |
| `Delete` | Delete selected clip (`Shift+Delete` toggles ripple) |
| `Ctrl+Z` / `Ctrl+Y` | Undo / Redo |
| `M` | Add / edit timeline marker at playhead |
| `[` / `]` | Jump to previous / next marker |
| `Shift+Z` | Fit entire timeline into view |
| `J` / `K` / `L` | Shuttle backward / pause / forward |
| `Ctrl+S` / `Ctrl+E` | Save project (`.vep`) / Open Export |

---

## License & Credits

- **KlipKit source code & built-in 738 transitions:** Released under the [MIT License](LICENSE).
- **Third-party notices:** See [THIRD_PARTY_NOTICES.txt](THIRD_PARTY_NOTICES.txt).
- **Showcase demo clips:** Excerpts from Blender Foundation's open movies [*Big Buck Bunny*](https://peach.blender.org/) and [*Sintel*](https://durian.blender.org/) (CC-BY 3.0) and open test footage (`jellyfish`).
