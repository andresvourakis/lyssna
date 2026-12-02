# Building Lyssna

## Build from source

You need Python 3.11 or later and [uv](https://docs.astral.sh/uv/).

```bash
uv sync          # install dependencies
make test        # run the tests
make run         # run the menu bar app from source
make app         # build Lyssna.app and the release zip
```

Run `make` to list every target. From source, macOS asks for Accessibility for your terminal app, not for Lyssna.

The Windows app is built on Windows: `uv sync --group build`, then `uv run python scripts/make_icon_win.py` and `uv run pyinstaller lyssna-win.spec --noconfirm`. The app lands in `dist\Lyssna`. GitHub builds it the same way in `.github/workflows/windows-build.yml`. See [CONTRIBUTING.md](../CONTRIBUTING.md) before opening a pull request.

## How it works

<details>
<summary>A short tour of the code</summary>

```
cli.py ──socket──▶ controller.py ◀── app.py (menu bar or tray, hotkeys, mouse gestures)
                        │                │
                     player.py        ui/ (selection_button, mini_player, panel)
                        │
          providers/ + cache.py + keystore.py
```

- `controller.py` owns playback and exposes every action once. The menu bar, hotkeys, floating player and the command line all call it.
- `mac/events.py` has the keyboard tap for hotkeys and a listen-only mouse tap that spots selection gestures. `selection.py` shows the play button only on proof that text was selected: a new selection reported through Accessibility, or a copy on select.
- `mac/capture.py` reads the selection through the Accessibility API first. Only where an app does not expose it does it send Command-C, then put the whole previous clipboard back.
- `text.py` strips markdown, code fences, URLs, tables and hashtags, then splits the text into sentences.
- `player.py` synthesizes up to four sentences ahead with two parallel requests, so stopping early does not pay for the rest, and plays them with AVAudioPlayer on the Mac (`mac/audio.py`) and Qt's audio output on Windows (`win/audio.py`). Speed changes are time-stretched with pitch preserved.
- `providers/` has one small class per voice provider. `providers/kokoro.py` runs the local voice and `download.py` fetches its model files once, with pinned hashes.
- `cache.py` keeps synthesized audio in `~/Library/Caches/Lyssna` (`%LOCALAPPDATA%\Lyssna\Cache` on Windows), so reading the same text again is free and instant.
- `dictation/` turns speech into text: `recorder.py` records in memory, `pipeline.py` runs a speech engine (`transcribers/`) and a cleanup engine (`cleaners/`), `insert.py` pastes the result, `vocabulary.py` and `learn.py` keep the dictionary, and `history.py` keeps the history.
- `meeting/` turns a meeting into a transcript: `capture.py` writes the microphone and the computer's sound to disk, `process.py` finds the speakers (`speakers.py`), drops echo from your track (`echo.py`), transcribes with Parakeet and builds the turns (`merge.py`), `store.py` keeps the meetings, and `session.py` runs a meeting from start to transcript. `mac/sysaudio.py` records the computer's sound with a Core Audio process tap; `win/sysaudio.py` has no recording yet.
- `keystore.py` stores API keys in the macOS Keychain (through `mac/credentials.py`) or in Windows Credential Manager (through `win/credentials.py`) and reads them at launch on a background thread. `migrate.py` carries over settings from the app's earlier name.
- `mac/ipc.py` is a Unix socket (`win/ipc.py` a named pipe on Windows), so the command line and the app share one player.
- `host.py` picks the Mac modules in `mac/` or their Windows twins in `win/`; the rest of the code reaches the system only through it.

</details>
