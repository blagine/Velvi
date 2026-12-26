<div align="center">

<h1>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/velvi-dark.png">
    <img src="assets/velvi-light.png" width="164" alt="Velvi">
  </picture>
</h1>

**Select text. Press <kbd>MB5</kbd>. Hear it read aloud.**

Velvi is an open-source reader for Windows. It speaks locally and highlights each word right on the page.

<a href="https://github.com/blagine/Velvi/releases/download/v1.5.0/VelviSetup.exe"><img src="assets/download-windows.svg" width="420" alt="Download Velvi v1.5.0 for Windows x64"></a>

Windows 10 &amp; 11 · 48 kHz speech · Offline reading after setup

[Get started](#get-started) &nbsp; · &nbsp; [Player controls](#player-controls) &nbsp; · &nbsp; [Settings tour](#settings-tour) &nbsp; · &nbsp; [Release notes](https://github.com/blagine/Velvi/releases/tag/v1.5.0)

**Hear Alba read along** · Press play and unmute the video to hear her voice.

</div>

https://github.com/user-attachments/assets/0253a45c-cfc5-42db-a9a5-f13056dc9998

<p align="center"><a href="https://github.com/blagine/Velvi/releases/download/v1.5.0/velvi-demo.mp4">Download the demo</a> · 8 seconds · 60 fps · <a href="assets/reading.png">Still image</a></p>

## Get started

1. **Run [VelviSetup.exe](https://github.com/blagine/Velvi/releases/download/v1.5.0/VelviSetup.exe).** Quit any older copy from the system tray first. Stay online during setup and allow about 5 GB of free space. The installer is unsigned, so Windows may show a publisher warning. [Verify the SHA-256 checksum](https://github.com/blagine/Velvi/releases/download/v1.5.0/VelviSetup.exe.sha256).
2. **Choose Hear a sample** when Velvi opens. If your mouse has no side buttons, choose **Change shortcuts** to set up keyboard controls.
3. **Select a paragraph** in a browser, editor, or document. Press <kbd>MB5</kbd> (the forward side button) to start. Press <kbd>MB4</kbd> (back) to pause or resume. Press <kbd>MB5</kbd> again to stop.

If Velvi is still starting, it queues your selection. Press **MB5** again to cancel. Right-click the blue eye in the system tray and choose **Getting started** to reopen the guide.

<p align="center"><img src="assets/getting-started.png" width="400" alt="First launch with shortcut hints and a button to hear a sample"></p>

<details>
<summary><b>What does the installer download?</b></summary>

With an empty cache, setup downloads about **1.35 GB** in total, including **890 MB** of speech, text normalization, and English word timing models. You can see the current package count, model progress, megabytes received, and transfer speed.

**Updating from v1.4.0?** Quit Velvi from the tray and run the new installer under the same Windows account. Setup checks your installed packages and models first. It can reuse a compatible installation without downloading them again. Your voices and settings stay in place.

<p align="center"><img src="assets/setup.png" width="540" alt="Velvi Setup showing overall progress and the current download speed"></p>

Setup verifies downloaded models and tests speech before creating desktop and Start Menu shortcuts. If a download fails, select **Open setup log** and run setup again. Completed, verified models are reused.

</details>

## Player controls

Click the blue circle to open the player. The progress ring unfolds into a timeline and keeps your place. The eye follows your pointer and pulses as Velvi speaks. The timer shows elapsed and total time. Hover over a control for a hint, or drag the circle to move it out of the way.

| Control | What you can do |
| --- | --- |
| **Timeline** | Drag to seek, or click a word on the page to jump straight to it. |
| **Play / pause** | Pause with a short fade and resume from the same word. |
| **Highlight** | Cycle through **Word**, **Sentence**, and **Off**. |
| **Auto-scroll** | Let the page follow the voice or scroll at your own pace. |
| **Volume** | Click to mute or unmute. Hover to reveal the slider. |
| **Speed** | Click to cycle through presets. Hover to fine-tune from **0.5× to 2.5×**. |
| **Gear** | Open Settings without going back to the tray. |

### Keep your place while scrolling

Velvi asks the source app to clear the original selection, then uses Windows OCR to find the words on screen. By default, a soft blue tint follows the spoken word. Hover over another word to preview where a click will take you.

While you scroll, the audio continues. Velvi hides the highlight and suspends word clicks until it can locate the passage again. English timing uses the generated audio and accounts for output latency. When alignment is uncertain, Velvi estimates the timing.

With auto-scroll on, Velvi aims to keep the current line near the middle of the reading area. After you scroll manually, it waits **2 seconds** before following again. Set **Settings → Playback → Return after scrolling** to any delay from 0.5 to 30 seconds. Velvi checks surrounding words to help distinguish repeated phrases.

**Reading a tricky layout?** Choose **Settings → Playback → Show highlights → Popup reader**. You can resize the text, scroll ahead, and use **Back to current** to return to the spoken word.

### Make highlights your own

In **Settings → Highlights**, choose **Soft**, **Classic**, **Brush**, **Orbit**, or **Wave** separately for speech and cursor hover. Pick one of ten colors, use the color wheel, or enter a hex code. Move the pointer across the sample to see both styles together before saving.

<p align="center"><img src="assets/highlights.png" width="780" alt="A blue Brush marks the spoken word while a purple Orbit surrounds the hovered word"></p>

## Settings tour

Double-click the tray icon or click the gear on the player. [View a still of the voice library and player](assets/preview.png).

Select a heart and choose **Save changes** to keep a voice in **Favorites**. The three voices you most recently used for reading appear above the list. Previews stay out of that history.

<p align="center"><img src="assets/voices.png" width="780" alt="Velvi Voices with three recent readers and red hearts beside Alba and George"></p>

<p align="center">
  <img src="assets/settings.gif" width="780" alt="The Settings window showing the voice library, file import, microphone recording, prompt-based voice generation, Shortcuts, Playback, Highlights, and Engine">
</p>

| Page | What you can change |
| --- | --- |
| **Voices** | Preview a voice and save it to switch at the current word. If you paused, Velvi waits for you to resume. |
| **Shortcuts** | Record keys, mouse buttons or combinations like Ctrl + Shift + R and Ctrl + MB6. Hold them together and release to finish. Esc cancels. |
| **Playback** | Set speed, volume, auto-scroll, and whether to hide the player when reading ends. **Smooth speech** groups related sentences and softens hiss. |
| **Highlights** | Choose separate colors and styles for speech and hover in the page and popup readers. |
| **Engine** | Choose 48 kHz with LavaSR or 24 kHz for lower CPU use. Adjust CPU threads and flow gain, reload the engine, or open local files. |

### Clone a voice

Open **Voices → Clone voice**. A short recording of someone speaking is enough. Use only recordings you have permission to use.

- **Audio clip** — Drop in a WAV, FLAC, or OGG file with at least three seconds of clear speech from one person.
- **Microphone** — Speak naturally for four to ten seconds in a quiet room.
- **Generate** — Describe a voice, such as *a warm narrator with a hint of mischief*. Adjust emotion, gender, speed, and pitch. First use downloads about **640 MB** of additional models, with progress shown in Settings.

Velvi ships with built-in voices. Your recordings and custom voices stay on your computer.

## Help and local files

<details>
<summary><b>What happens to my text?</b></summary>

Velvi reads the selection through Windows UI Automation. If the app doesn't expose the selection, Velvi tries copying it and restoring the clipboard. Text normalization, speech synthesis, and word timing run on your computer. Once the reader models are installed, reading works offline.

</details>

<details>
<summary><b>What if nothing happens when I press the shortcut?</b></summary>

Check the tray status and try **Test Read Sample**. If that works, reselect the text and record your shortcut again in **Settings → Shortcuts**. If the voice fails to load, try **Reload Engine / Voice** from the tray menu. **Settings → Engine → Open log** opens the app log.

**Extra mouse button missing?** Velvi can read extra buttons when the driver reports them through Windows Raw Input. If a DPI or macro button sends no distinct input, assign an unused key such as F13 or F14 in your mouse software and record it in Velvi. A plain left click stays available for normal selection. You can combine it with a modifier. The reserve option applies to the final keyboard key or standard mouse button. Raw Input events still reach other applications.

</details>

<details>
<summary><b>Where are my files, and how do I uninstall?</b></summary>

The Windows installer uses `%LOCALAPPDATA%\Velvi` for settings, voices, logs, and speech models by default. The timing model uses the PyTorch cache. Some optional voice models use the Hugging Face cache.

Velvi starts at sign-in by default. Uncheck **Start with Windows** in the tray menu to disable it. To uninstall, quit Velvi and remove it from Windows **Installed apps**. Your settings, voices, and model cache are kept.

</details>

## Development and credits

[Set up the source and run tests](CONTRIBUTING.md) · [Report an issue](https://github.com/blagine/Velvi/issues) · [MIT License](LICENSE)

Velvi uses [VelvetVoice](https://github.com/ysharma3501/VelvetVoice) by Yatharth Sharma (Apache-2.0 / CC BY 4.0) for speech synthesis and Wav2Vec2 for English word timing.

The start and stop sounds adapt *Bubble Pop 08* by Universfield.
