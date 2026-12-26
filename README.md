<div align="center">

# Velvi

**Select text. Press MB5. Listen while Velvi follows the words on your screen.**

<a href="https://github.com/blagine/Velvi/releases/download/v1.3.0/VelviSetup.exe"><img src="assets/download-windows.svg" width="420" alt="Download Velvi v1.3.0 for Windows x64"></a>

Windows 10 &amp; 11 · Local speech synthesis · 48 kHz audio

[Release notes](https://github.com/blagine/Velvi/releases/tag/v1.3.0) · [SHA-256 checksum](https://github.com/blagine/Velvi/releases/download/v1.3.0/VelviSetup.exe.sha256)

![Velvi voice library and expanded floating player](assets/preview.png)

</div>

## Get started

1. Quit any running copy of Velvi from the system tray. [Download and run VelviSetup.exe](https://github.com/blagine/Velvi/releases/download/v1.3.0/VelviSetup.exe). The installer is unsigned, so Windows may show a publisher warning.
2. Stay online while setup installs a private Python runtime, the reader, and approximately 890 MB of models. Allow about 5 GB of free space during installation. Each model shows its download percentage, size, and speed. Setup checks the files and tests speech before creating shortcuts.
3. Look for the blue Velvi icon in the Windows system tray. Select a paragraph in a browser, document, or editor and press **MB5** (the forward side button). Press **MB4** to pause or resume.

**No side buttons?** Right-click the tray icon, open **Settings → Shortcuts**, and record a keyboard binding for each action.

## Reading controls

| To do this | Use this control |
| --- | --- |
| Read a selection or stop playback | MB5 |
| Pause or resume | MB4 |
| Expand or collapse the player | Click the blue circle |
| Move the player | Drag the circle |
| Seek | Drag the vertical progress bar or click a highlighted word |
| Change volume or speed | Hover over the corresponding button, then drag the slider |
| Switch between word, sentence, and no highlighting | Click the highlight button |
| Toggle automatic scrolling | Click the scroll button |
| Open Settings | Click the gear on the expanded player or use the tray menu |

The player's eye moves toward the pointer and reacts to speech. The progress ring unfolds into a timeline when you expand the player.

### Follow the text

Velvi captures selected text using Windows UI Automation or a copy-and-restore clipboard fallback. It then asks the source app to clear the selection. Windows OCR locates the words on screen. When you scroll, Velvi hides the highlights and suspends word clicks until it can locate the text again.

Velvi matches English words to the generated speech locally and uses estimated timings when alignment is uncertain. If a page layout is hard to track, choose **Settings → Playback → Show highlights → Popup reader**.

### Choose a voice

Open **Settings → Voices** to preview built-in voices. **Add voice** lets you import a recording, record with a microphone, or describe a voice to generate. For a clone, use at least three seconds of clear speech you have permission to use. Generating a voice downloads about 640 MB of additional model files on first use.

### Local files and startup

After setup, reading works offline. Your selected text is processed on your computer. The installed app keeps its settings, logs, and speech models under `%LOCALAPPDATA%\Velvi` by default. The English timing model uses the PyTorch cache.

Velvi starts at sign-in by default. You can switch this off under **Settings → Playback**. To uninstall, quit Velvi and use Windows **Installed apps**. Your settings, voices, and model cache are kept.

If setup stops, open the setup log from the installer or check `%LOCALAPPDATA%\Velvi\setup.log`. Run setup again to reuse verified model downloads.

## Development and credits

See [Contributing](CONTRIBUTING.md) for source setup, tests, and installer builds. [Report an issue](https://github.com/blagine/Velvi/issues).

Velvi is available under the [MIT License](LICENSE). Speech synthesis is powered by [VelvetVoice](https://github.com/ysharma3501/VelvetVoice) by Yatharth Sharma (Apache-2.0 / CC BY 4.0).
