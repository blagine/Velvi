<div align="center">

# Velvi

### Open-Source Local Speechify Alternative for Windows — 48 kHz Neural Read-Aloud

**Highlight any text anywhere. Press `MB5`. Hear it immediately.**  
Zero cloud costs. Zero subscriptions. 100% local on your machine.

<p>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-0098F7?style=flat-square" alt="MIT License"></a>
  <img src="https://img.shields.io/badge/Platform-Windows%2010%2F11-0078D4?style=flat-square&logo=windows" alt="Windows 10/11">
  <img src="https://img.shields.io/badge/Python-3.10%2B-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python 3.10+">
  <img src="https://img.shields.io/badge/Audio-48%20kHz%20LavaSR-1E88E5?style=flat-square" alt="48 kHz LavaSR">
  <img src="https://img.shields.io/badge/Privacy-100%25%20Local%20%26%20Offline-2EA043?style=flat-square" alt="100% Local & Offline">
  <a href="https://github.com/ysharma3501/VelvetVoice"><img src="https://img.shields.io/badge/Engine-VelvetVoice-6E40C9?style=flat-square" alt="Powered by VelvetVoice"></a>
</p>

<br/>

![Velvi — floating eye-tracking blob, peel-and-unroll scrubber, 5-circle control stack, and click-to-seek reader overlay](assets/preview.png)

</div>

---

## Why Velvi?

Built-in dictation tools like **Wispr Flow** turned speech-to-text into a single effortless gesture. **Velvi** reverses that idea into a lightweight, open-source **text-to-speech reader** and **Speechify alternative for Windows** powered by [VelvetVoice](https://github.com/ysharma3501/VelvetVoice).

No copy-pasting into browser tabs. No Electron bloat. No monthly subscription. Just highlight text in Chrome, Edge, Firefox, VS Code, Electron apps, Word, or PDF viewers, press **`F6`**, and Velvi starts streaming crisp **48 kHz LavaSR-enhanced neural speech** right away.

---

## Key Features

- **Animated Floating Blue Blob** — Hidden when idle, summoned only when reading. The darker inner audio visualizer dances live to the speech spectrum and tracks your mouse cursor like an eye.
- **Continuous Peel-and-Unroll Scrubber** — Click the blob to morph the circular progress ring smoothly down into a full-length vertical scrubber, carrying the exact playback progress across the transition.
- **Progressive 5-Circle Control Stack** — Cleanly stacked controls with decreasing blue saturation:
  1. **Play / Pause** *(synced with global `F5`)*
  2. **Highlight Mode** (`Word` / `Sentence` / `Off`)
  3. **Auto-Scroll Toggle**
  4. **Volume** *(click to mute, hover to slide `0–100%`)*
  5. **Playback Speed** *(click presets, hover to slide `0.5×–2.5×`, pitch-preserving via Pedalboard)*
- **On-Screen In-Place Highlighting (Default)** — Highlights the **actual words right on your page** (Chrome, Edge, VS Code, Electron apps, Word, PDFs) using a 100% transparent, click-through overlay powered by **Windows' built-in WinRT OCR** (**0 model downloads, 0 VRAM, ~32 ms**). Hover any word on the page to preview your seek target, left-click it to jump straight there, and scroll naturally — or switch to the optional **Popup Reader Window** anytime in Settings or the tray menu!
- **Universal Selected-Text Capture** — Uses **Windows UI Automation** first (zero clipboard flicker), with a safe `Ctrl+C` fallback that backs up and restores your clipboard and never reads stale clipboard contents.
- **Built for Wispr Flow Users** — Press **`MB4`** *(Side Back / XButton1)* to pause/resume Velvi while passing the press straight through untouched to Wispr Flow for seamless dictation. Press **`MB5`** *(Side Forward / XButton2)* while idle to read, or while speaking to stop and dismiss immediately. Every trigger can be rebound live to any mouse button or keyboard key in Settings!
- **4-Tab Settings Studio** — Accessible right from the **`⚙` gear button** on the expanded blob or the tray icon: manage/preview voices, import `.wav/.flac/.ogg` clones, **record your own voice via microphone**, **generate new AI voices from text prompts**, bind live mouse/keyboard triggers, tune font size, and tweak engine parameters.
- **Fast Local Hybrid Engine** — Runs **VelvetTTS (`small`, 48 kHz + LavaSR)** on 3 CPU threads alongside a GPU-accelerated neural text normalizer (with automatic CPU fallback for non-NVIDIA laptops).
- **Custom Voice Cloning** — Use built-in preset voices or drop in any clean 3+ second `.wav` recording right from Settings.
- **Quiet Windows Startup** — Launches silently to the system tray on sign-in with near-zero idle CPU usage.

---

## One-Click Windows Install

Open **PowerShell** and paste:

```powershell
irm https://raw.githubusercontent.com/blagine/Velvi/main/install.ps1 | iex
```

Or clone this repository and double-click **`install.bat`**.

The installer automatically:
1. Installs [`uv`](https://github.com/astral-sh/uv) if not already present.
2. Creates an isolated Python 3.12 virtual environment.
3. Detects NVIDIA GPU vs CPU and installs the matching PyTorch runtime.
4. Installs Velvi, creates a **Velvi** Desktop shortcut, and enables automatic launch on Windows sign-in.
5. Starts Velvi — on first launch it downloads ~490 MB of local VelvetVoice model weights once from Hugging Face into `%LOCALAPPDATA%\Velvi\models`.

> **Requirements:** Windows 10 or Windows 11 (64-bit). Runs comfortably on CPU-only laptops; an NVIDIA GPU accelerates text normalization even further.

---

## Controls

| Action | Default Trigger |
| :--- | :--- |
| Capture selection & start reading / Stop & dismiss | **`MB5`** *(Side Forward / XButton2 — rebindable live)* |
| Pause / Resume *(passes through to Wispr Flow)* | **`MB4`** *(Side Back / XButton1 — rebindable live)* |
| Expand / Collapse control stack | Left-click blob *(drag to reposition)* |
| Open Settings Studio (voices, cloning, triggers) | **`⚙` gear button** on expanded blob or right-click tray icon |
| Follow-Along Style | **`On-Screen Flow`** *(default)* or **`Popup Reader Window`** in Settings / Tray |
| Scrub timeline | Click or drag the vertical playhead |
| Volume & Speed sliders | Hover over the Volume or Speed circle |

---

## Architecture & Performance

Velvi skips the heavy voice-generation embeddings model and uses a hybrid streaming pipeline tuned for low latency and low VRAM:

| Component | Configuration | Measured Performance |
| :--- | :--- | :--- |
| **TTS Backbone** | VelvetVoice `small` (18M), `flow_gain=0.9`, `CPU (3 threads)` | ~10.8× realtime end-to-end |
| **Audio Output** | `48 kHz` + **LavaSR** enhancement (CPU, 3 threads) | ~137 ms/sentence · **0 extra VRAM** |
| **Text Normalizer** | Neural GGUF (`text_normalizer.gguf`), **always ON** | ~113–176 ms/sentence on GPU *(CPU fallback supported)* |
| **Streaming** | Sentence-chunked priority queue with in-memory 48 kHz cache | Instant replay/scrubbing + priority seek-ahead |
| **Time-Stretching** | `pedalboard.time_stretch` (`preserve_formants=True`) | Natural pitch at `0.5×–2.5×` speed |

*(Benchmarked on an RTX 3060 Laptop 6 GB + Intel Alder Lake CPU. LavaSR on 3 CPU threads matched CUDA latency within 1 ms while using zero extra VRAM and loading 1.24 s faster.)*

---

## Custom Voice Cloning

1. Right-click the **Velvi** icon in the Windows system tray.
2. Click **Open Settings…**.
3. Click **Browse…** next to **Voice** and select any clean 3+ second `.wav` recording.
4. Click **Save** — Velvi encodes your voice once in memory and remembers it across restarts.

---

## Troubleshooting & FAQ

- **Nothing happens when I press `MB5`?** Make sure text is actively highlighted and check the Velvi tray tooltip (`Ready`). If your mouse software remaps side buttons to custom keys, open **Settings Studio → Controls & Triggers → Record…** and press your button directly to bind it!
- **First launch seems slow?** On first run, Velvi downloads the ~490 MB VelvetVoice model weights once. Subsequent launches load in ~3 seconds.
- **Does Velvi send my text anywhere?** Never. After the one-time model download, **100% of text normalization and speech synthesis runs offline on your PC**.
- **Where are logs & settings stored?** In `settings.json` and `velvi.log` inside your install folder (or `%LOCALAPPDATA%\Velvi`).

---

## Contributing

Contributions, bug reports, and ideas are very welcome! See [CONTRIBUTING.md](CONTRIBUTING.md) for local development setup and running the test suite.

---

## License & Attribution

- **Velvi** is open-source under the [MIT License](LICENSE).
- Powered by [VelvetVoice](https://github.com/ysharma3501/VelvetVoice) (Apache-2.0 / CC-BY-4.0) by Yatharth Sharma.
