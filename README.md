<div align="center">

<h1>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/velvi-dark.png">
    <img src="assets/velvi-light.png" width="132" alt="Velvi">
  </picture>
</h1>

**Select text. Press <kbd>MB5</kbd>. Hear it read aloud.**

Velvi is an open-source reader for Windows. It speaks locally and highlights each word right on the page.

<a href="https://github.com/blagine/Velvi/releases/download/v1.3.0/VelviSetup.exe"><img src="assets/download-windows.svg" width="420" alt="Download Velvi v1.3.0 for Windows x64"></a>

Windows 10 &amp; 11 · 48 kHz speech · Offline reading after setup

[Get started](#get-started) &nbsp; · &nbsp; [Player controls](#player-controls) &nbsp; · &nbsp; [Settings tour](#settings-tour) &nbsp; · &nbsp; [Release notes](https://github.com/blagine/Velvi/releases/tag/v1.3.0)

<img src="assets/velvi.gif" width="100%" alt="Velvi reads two sentences from its release notes. The ring unfolds into a seek bar. Highlighting pauses during a scroll and resumes on the current word.">

[**Hear Anna read this passage**](https://github.com/blagine/Velvi/raw/refs/heads/main/assets/velvi-demo.mp4) · 9-second MP4 &nbsp; | &nbsp; [Still image](assets/reading.png)

</div>

## Get started

1. **Run [VelviSetup.exe](https://github.com/blagine/Velvi/releases/download/v1.3.0/VelviSetup.exe).** Quit any older copy from the system tray first. Stay online during setup and allow about 5 GB of free space. The installer is unsigned, so Windows may show a publisher warning. [Verify the SHA-256 checksum](https://github.com/blagine/Velvi/releases/download/v1.3.0/VelviSetup.exe.sha256).
2. **Find the blue eye in the Windows system tray.** Once Velvi is ready, right-click it and choose **Test Read Sample** to check your audio.
3. **Select a paragraph** in a browser, editor, or document. Press <kbd>MB5</kbd> (the forward side button) to start. Press <kbd>MB4</kbd> (back) to pause or resume. Press <kbd>MB5</kbd> again to stop.

> [!TIP]
> **No mouse side buttons?** Double-click the tray icon, open **Shortcuts**, and choose **Record** beside each action. Press the key you want, then select **Save changes**.

<details>
<summary><b>What does the installer download?</b></summary>

Setup installs a private Python runtime, the reader, its dependencies, and about **890 MB** of speech, text normalization, and English word timing models. You can see the current step, percentage, megabytes received, and transfer speed for each model.

<p align="center"><img src="assets/setup.png" width="540" alt="Velvi Setup showing overall progress and the current download speed"></p>

Setup verifies downloaded models and tests speech before creating desktop and Start Menu shortcuts. If a download fails, select **Open setup log** and run setup again. Completed, verified models are reused.

</details>

## Player controls

Click the blue circle to open the player. The progress ring unfolds into a timeline and keeps your place. The eye follows your pointer and pulses as Velvi speaks. Drag the circle to move it out of the way.

| Control | What you can do |
| --- | --- |
| **Timeline** | Drag to seek, or click a word on the page to jump straight to it. |
| **Play / pause** | Stop for a moment and resume from the same word. |
| **Highlight** | Cycle through **Word**, **Sentence**, and **Off**. |
| **Auto-scroll** | Let the page follow the voice or scroll at your own pace. |
| **Volume** | Click to mute or unmute. Hover to reveal the slider. |
| **Speed** | Click to cycle through presets. Hover to fine-tune from **0.5× to 2.5×**. |
| **Gear** | Open Settings without going back to the tray. |

### Keep your place while scrolling

Velvi asks the source app to clear the original selection, then uses Windows OCR to find the words on screen. A soft blue tint follows the spoken word. Hover over another word to preview where a click will take you.

While you scroll, the audio continues. Velvi hides the highlight and suspends word clicks until it can locate the passage again. English timing uses the generated audio and accounts for output latency. When alignment is uncertain, Velvi estimates the timing.

**Reading a tricky layout?** Choose **Settings → Playback → Show highlights → Popup reader**. You can resize the text, scroll ahead, and use **Back to current** to return to the spoken word.

## Settings tour

Double-click the tray icon or click the gear on the player. [View a still of the voice library and player](assets/preview.png).

<p align="center">
  <img src="assets/settings.gif" width="780" alt="The Settings window showing the voice library, file import, microphone recording, prompt-based voice generation, Shortcuts, Playback, and Engine">
</p>

| Page | What you can change |
| --- | --- |
| **Voices** | Search and preview built-in and custom voices. Select a voice and save it as your reader. |
| **Shortcuts** | Bind a key or mouse button, resolve conflicts, and choose when other apps receive the read shortcut. Toggle start and stop sounds. |
| **Playback** | Adjust speed, volume, highlights, auto-scroll, and launch at sign-in. Reset the player and reader positions. |
| **Engine** | Choose 48 kHz with LavaSR or 24 kHz for lower CPU use. Adjust CPU threads and flow gain, reload the engine, or open local files. |

### Add a voice

In **Voices → Add voice**, choose one of three ways to create a voice on your PC.

- **Import file** — Drop in a WAV, FLAC, or OGG file with at least three seconds of clear speech from one person.
- **Record** — Speak naturally for four to ten seconds in a quiet room. Use recordings you have permission to use.
- **Generate** — Describe a voice, such as *a warm narrator with a hint of mischief*. Adjust emotion, gender, speed, and pitch. First use downloads about **640 MB** of additional models, with progress shown in Settings.

## Help and local files

<details>
<summary><b>What happens to my text?</b></summary>

Velvi reads the selection through Windows UI Automation. If the app doesn't expose the selection, Velvi tries copying it and restoring the clipboard. Text normalization, speech synthesis, and word timing run on your computer. Once the reader models are installed, reading works offline.

</details>

<details>
<summary><b>What if nothing happens when I press the shortcut?</b></summary>

Check the tray status and try **Test Read Sample**. If that works, reselect the text and record your shortcut again in **Settings → Shortcuts**. If the voice fails to load, try **Reload Engine / Voice** from the tray menu. **Settings → Engine → Open log** opens the app log.

</details>

<details>
<summary><b>Where are my files, and how do I uninstall?</b></summary>

The Windows installer uses `%LOCALAPPDATA%\Velvi` for settings, voices, logs, and speech models by default. The timing model uses the PyTorch cache. Some optional voice models use the Hugging Face cache.

Velvi starts at sign-in by default. Uncheck **Start with Windows** in the tray menu to disable it. To uninstall, quit Velvi and remove it from Windows **Installed apps**. Your settings, voices, and model cache are kept.

</details>

## Development and credits

[Set up the source and run tests](CONTRIBUTING.md) · [Report an issue](https://github.com/blagine/Velvi/issues) · [MIT License](LICENSE)

Velvi uses [VelvetVoice](https://github.com/ysharma3501/VelvetVoice) by Yatharth Sharma (Apache-2.0 / CC BY 4.0) for speech synthesis and Wav2Vec2 for English word timing.
