# Privacy

Lyssna is an app for the Mac and for Windows that reads selected text aloud, types what you dictate and makes transcripts of meetings. This page lists everything it touches, where it keeps it, and what leaves the computer. It describes the code in this repository. The sections below describe the Mac app; [On Windows](#on-windows) lists where the Windows app keeps its data and what it does differently.

## In short

- With the local voice (Kokoro, the default) or the system voice of macOS or Windows, text never leaves the computer.
- With a cloud voice, each sentence goes to that provider over HTTPS, with the user's own key.
- Dictation runs on the computer by default: the recording and the text never leave it. With an online engine, the recording or the text goes to that provider, with the user's own key.
- Swedish, when you add it, runs on the computer like English. Swedish recordings, transcripts and text read aloud stay on the computer.
- The microphone is on only while you dictate or record a meeting. Dictation recordings stay in memory and are never saved or logged.
- A meeting recording is written to disk while it records, turned into a transcript on the computer and then deleted. The transcript stays on the computer until you delete it. Nothing about a meeting is sent anywhere.
- No analytics, no telemetry, no crash reporting, no update checks. Lyssna makes no network requests other than the ones listed below.
- The Support Lyssna links open the Lyssna website in your browser, and only when you click one. The link carries nothing about you or your usage, and the app itself sends nothing.
- An administrator can force local-only mode on managed Macs and PCs. It covers reading and dictation.

## What Lyssna touches, and where it is kept

| Data | Where | How long |
| ---- | ----- | -------- |
| Selected text | In memory only, while it is read | Until the reading ends |
| Clipboard | Read as a fallback, to spot a copied selection, and used to paste dictation (see below) | Not stored |
| Microphone recording | In memory while you dictate; a failed one is saved in `~/Library/Application Support/Lyssna/dictation/failed/` (readable only by the user) | Until it is turned into text; a cancelled one is kept a few seconds for Undo; a failed one until it is retried, deleted or 24 hours old |
| Dictation history | `~/Library/Application Support/Lyssna/dictation/history.json` (readable only by the user) | 30 days by default (see below) |
| Dictionary | `~/Library/Application Support/Lyssna/dictation/vocabulary.json` (readable only by the user) | Until removed in **History > Dictionary** |
| Dictation models | `~/Library/Application Support/Lyssna/dictation/models/` | Until uninstalled |
| Meeting recording | `~/Library/Application Support/Lyssna/meetings/<id>/` (`me.wav` and `others.wav`, readable only by the user) | Until the transcript is made; until the meeting is deleted if `keep_audio = true` is set or the transcript could not be made |
| Meeting transcripts and speaker names | `~/Library/Application Support/Lyssna/meetings/<id>/meeting.json` (readable only by the user) | Until you delete the meeting |
| Speaker models | `~/Library/Application Support/Lyssna/dictation/models/` | Until uninstalled |
| Swedish models (speech, language helper and voice), only if you add Swedish | `~/Library/Application Support/Lyssna/dictation/models/` | Until you remove Swedish, or until uninstalled |
| API keys | macOS login Keychain, service `io.github.andresvourakis.lyssna`, one item per provider (`inworld`, `cartesia`, `elevenlabs`, `openai`, `anthropic`) | Until removed in **Settings > API Keys** (the Anthropic key only in Keychain Access) or in Keychain Access |
| Audio cache | `~/Library/Caches/Lyssna/` | Capped at 500 MB, or off (see below) |
| Usage counter | `~/Library/Application Support/Lyssna/usage.json` | Up to 12 months |
| Local voice model | `~/Library/Application Support/Lyssna/kokoro/` | Until uninstalled |
| Settings | `~/.config/lyssna/config.toml` (readable only by the user) | Until uninstalled |
| Logs | `~/Library/Logs/Lyssna/lyssna.log` | Rotated at 1 MB, two older files kept |

**Selected text.** Lyssna asks the front app for the selection through the macOS Accessibility API. If the app does not expose it, Lyssna sends Command-C, reads the copied text, and about half a second later puts the previous clipboard back as it was: every item in every format, such as rich text, images and files. If the clipboard was empty, it is left empty. If nothing is selected, Lyssna reads whatever text is on the clipboard.

**The play button and the clipboard.** Some programs, such as terminal apps, copy what you select and do not tell the Accessibility API about it. So when you press the mouse, Lyssna notes the clipboard's change counter (a number, not the contents). After a drag or a double-click, if another app changed the clipboard meanwhile, Lyssna reads the clipboard's text to see whether it holds a word, and shows the play button if it does. Clicking that button reads the clipboard. Lyssna's own clipboard changes never count. The text is not stored, and the log records only its length.

**Microphone.** Lyssna turns the microphone on when you start a dictation and off when it ends, so the orange indicator in the menu bar shows only while you dictate. At launch it prepares the audio engine without turning the microphone on. The recording is kept in memory as audio samples, turned into text, then dropped. It is never logged. If a dictation fails, its recording is saved on this Mac so you can retry it. It is deleted when the retry works, when you delete the entry or clear History, or after 24 hours, whichever comes first. With history turned off it is never saved. When you cancel a dictation, the recording stays in memory for a few seconds so Undo can bring it back.

**Pasting dictated text.** macOS has no general way to type text into another app, so Lyssna puts the text on the clipboard, presses Command-V, and about half a second later puts the previous clipboard back (every item in every format), unless something else was copied in the meantime. The dictated text is marked on the clipboard as transient and concealed (the nspasteboard.org convention), so clipboard managers that follow it neither record nor show it. When no text field is in front, the text is left on the clipboard as a normal entry for you to paste.

**Learning corrections.** Right after a paste, Lyssna watches the text field it pasted into, so it can learn a name or word you correct. It reads that one field's text through the Accessibility API a few times a second, for at most a minute, and stops as soon as you move to another field, another app comes to the front or another dictation starts. The field's text stays in memory. Only the corrected word and the form it replaced (1 to 3 words each) are saved, in the dictionary. Turn this off with `auto_learn = false` under `[dictation]` in the config file.

**Meeting recording.** **Start Meeting** in the Lyssna menu, or its hotkey, records two tracks: the microphone (you) and the computer's sound (the other people in the call). Both are written as WAV files to the meeting's folder while it records, so a meeting is not lost if Lyssna quits; an unfinished one is picked up at the next launch. The pill itself becomes the meeting capsule, with a red dot, for as long as it records (with **Settings > Hide Pill During Meetings** on, it tucks into the screen edge until the pointer comes near), and the menu bar shows the running time. The recording stops when you stop it, after 10 minutes with nobody talking, or after 3 hours (`silence_minutes` and `max_hours` under `[meeting]`). Lyssna leaves its own read-aloud voice out of the computer's sound. To offer to record a call, Lyssna checks every 2 seconds which apps are using the microphone; it reads only their names, never their sound, keeps nothing and asks for no permission, and **Settings > Ask to Record Calls** (`detect_calls = false` under `[meeting]`) turns it off.

Lyssna then makes the transcript on this Mac, with the same Parakeet model dictation uses and two speaker models that tell the other voices apart. Your microphone is labelled "Me" and the other voices "Speaker 1", "Speaker 2" and so on. Lyssna does not know who they are; the names you give them are saved in the meeting's file. Once the transcript is made, the audio is deleted, unless `keep_audio = true` is set under `[meeting]`. If the transcript cannot be made, the audio is kept so nothing is lost. **Delete meeting…** in the Meetings window deletes the meeting's folder with its transcript and any audio. **Copy transcript** only puts the transcript on the clipboard; where you paste it is up to you.

**Recording other people.** Tell everyone in the meeting that you are recording it. In some places it is against the law to record people without their consent. Before the first meeting Lyssna shows a reminder with a message you can paste in the call's chat, and at the start of each later one a notice says to tell the others.

**Dictation history.** Each dictation is kept so you can find it again in the **History** window: the pasted text, the speech model's transcript before any correction, the number of words, the seconds of audio and the engines used. Audio is kept only for a failed dictation, so you can retry it (see Microphone). Entries are deleted after 30 days; `history_days` under `[dictation]` changes that (0 keeps nothing and deletes what is there, -1 keeps everything). **Clear History…** in the History window deletes every entry. Totals for the window (words, dictations, seconds) are counts only and stay after the entries are deleted.

**Dictionary.** Names and words the speech model gets wrong, with the exact spelling and the short wrong forms they were heard as. Words come from you (typed in the History window) or from corrections Lyssna learned. A word you delete is remembered as deleted, so it is not learned again.

**API keys.** Keys are stored in the Keychain and are never written to the log. Two exceptions put a key in the config file instead: if the Keychain refuses to store it, or if the user writes it there by hand. The config file and its folder are readable only by the user's account. Keys can also come from environment variables such as `INWORLD_API_KEY`. **Settings > API Keys** removes a saved key from the Keychain and from the config file.

**Audio cache.** Each synthesized sentence is saved as an audio file, named by a SHA-256 hash of the voice provider, voice and text. The text itself is not stored, but the audio is a recording of it. The cache is capped by `cache_max_mb` in the config (default 500 MB; 0 means no cap). Past the cap, the files used longest ago are deleted first. **Settings > Clear Audio Cache** empties it at once. Set `cache = false` at the top of the config file to turn the cache off: no audio is then written to or read from disk. Files cached before that stay until **Clear Audio Cache**.

**Usage counter.** The number of characters read per paid voice provider per month, and for paid dictation engines the seconds of audio, the token counts and the estimated cost per month, used for the cost estimate in the menu. Free voices and the dictation engines on the Mac are not counted. Each update drops months older than the last 12. No text, no timestamps beyond the month.

## What leaves the Mac

**Local voice (Kokoro) or macOS system voice:** nothing. The one exception is the one-time download of the Kokoro model files (about 210 MB) from the kokoro-onnx project's releases on GitHub (github.com). Lyssna sends nothing in that request beyond a normal HTTPS download, and checks each file against a fixed SHA-256 hash. On a Mac that has the voice model from Lyssna 0.3.2 or earlier, Lyssna downloads the newer model file once in the background, the same way, and then deletes the old one.

**Cloud voice (Inworld, Cartesia, ElevenLabs, OpenAI):** the text of each sentence, the voice and model name, and the user's key go over HTTPS to that provider:

| Voice provider | Endpoint |
| ------ | -------- |
| Inworld TTS-2, Inworld TTS-2 Flash | `api.inworld.ai` |
| Cartesia Sonic | `api.cartesia.ai` |
| ElevenLabs | `api.elevenlabs.io` |
| OpenAI TTS | `api.openai.com`, or the `base_url` set under `[openai]` (https only; plain http is allowed only to localhost) |

Lyssna sends up to four sentences ahead of the one playing, not the whole text at once. Sentences skipped over or never reached are not sent. Text served from the audio cache is not sent again. What the provider does with the text is governed by that provider's terms and the user's account with them. Adding a key also sends one fixed test sentence ("Hello from Lyssna.") to check that the key works.

The menu always shows where text goes with the current voice provider: "Text stays on this Mac" or "Text is sent to" the provider.

**Dictation on this Mac (Parakeet and S1-mini, the default):** nothing. The one exception is the one-time download of the model files (about 1.1 GB on Apple silicon, about 660 MB on Intel, where only the speech model runs) from huggingface.co, which hands the large files to its download network (hosts under `cdn.hf.co`, such as `us.aws.cdn.hf.co`). Lyssna sends nothing in those requests beyond a normal HTTPS download, and checks each file against a fixed SHA-256 hash.

**Meeting notes:** nothing. The recording, the transcript and the speaker names stay on the Mac. The one exception is the one-time download of the two speaker models (about 36 MB) from huggingface.co, the first time you start a meeting, in the same way as the dictation models.

**Swedish:** nothing. Swedish dictation, Swedish meeting transcripts and Swedish reading aloud run on the Mac like English, and the audio and text stay there. Lyssna tells Swedish from English on the Mac too. The one exception is the one-time download, when you add Swedish, of KB-Whisper small (Swedish speech), Whisper tiny (which language was spoken) and the Supertonic 3 voice with its LICENSE file, about 850 MB in total, from huggingface.co, in the same way as the dictation models. If Swedish is not added, nothing is downloaded for it. When Lyssna notices Swedish in what you dictate or read, it only shows a message offering to add it, and sends nothing.

**Online dictation engines:** with the user's own key, over HTTPS:

| Engine | What is sent | Endpoint |
| ------ | ------------ | -------- |
| OpenAI (gpt-transcribe), speech to text | The recording as a WAV file, the model name, the language and up to 100 dictionary words as hints | `api.openai.com/v1/audio/transcriptions`, or the `base_url` set under `[openai]` |
| Inworld STT, speech to text | The recording as WAV audio, the model name, the language and up to 100 dictionary words as hints | `api.inworld.ai/stt/v1/transcribe` |
| Claude Haiku 5.5 (Anthropic), cleanup | The transcript, the dictionary words and Lyssna's fixed cleanup instructions and examples | `api.anthropic.com/v1/messages` |

Saving a dictation key in the setup window checks it with one request that costs nothing and sends no recording or text: a list of models, from `api.openai.com/v1/models` (or the `base_url`) or `api.anthropic.com/v1/models`. What the provider does with the audio or text is governed by that provider's terms and the user's account with them.

The menu shows where dictation goes: "Speech stays on this Mac", or "Speech is sent to" a provider, plus "text is sent to" a provider when an online engine cleans it up.

**Installer and uninstaller scripts** download from github.com and raw.githubusercontent.com. The app itself never checks for updates.

## What the logs contain

The log records events, not content. It never contains the text being read, dictated text or audio, meeting transcripts, titles or speaker names, clipboard contents, API keys or a provider's error responses. A reading writes lines such as `speaking 412 chars from selection (accessibility)` and `synthesized chunk 3 (88 chars) in 0.41s via inworld`: lengths, sentence numbers, timings, and the provider name. When a reading fails, the log records the provider, the error type, the HTTP status if there is one and the length of the error message, for example `chunk 3 failed via inworld: ProviderError, HTTP 401, 87 chars of detail not logged`. The message itself is only shown briefly on screen. A dictation writes lines with the seconds of audio, the number of words, the engines, timings and token counts. A meeting writes lines when it starts and stops, with its length in seconds, the sample rate of each track, and for the transcript the number of pieces, words, turns and speakers and how long it took. Other lines record settings changes (voice provider, voice id, play button on or off, dictation engines), player window positions, display names and sizes, download progress and file paths in the user's home folder.

## Permissions

- **Accessibility.** Needed to read the selected text, to receive the global hotkeys and the dictation key, to paste dictated text and to notice corrections right after a paste. The keyboard listener looks at each key press only to check whether it is one of Lyssna's hotkeys. It takes those hotkeys for itself and passes every other key through unchanged; keys are not stored or logged. The mouse listener is listen-only: it notices drags and double-clicks so the play button can appear, and cannot block or change input. Nothing is recorded.
- **Microphone.** Needed to dictate. macOS asks the first time you dictate or start a meeting, or when you click **Allow** in the setup window. The microphone is on only while you dictate or record a meeting.
- **System Audio Recording.** Needed only for meeting notes, to record the other people in a call. It needs macOS 14.2 or later. macOS asks the first time a meeting starts, or when you click **Allow** on the computer sound row in the setup window. You can change it in System Settings > Privacy & Security > Screen & System Audio Recording. Without it, a meeting records only your microphone.
- **Network.** Only for the requests above.
- **Login item.** Only if the user turns on **Settings > Start at Login**.

The command line talks to the app through a Unix socket in `~/Library/Application Support/Lyssna/` that only the user's account can open.

## Enforcing local-only

- Per user: turn on **Settings > Keep Everything on This Mac**, or set `local_only = true` at the top of `~/.config/lyssna/config.toml`. Every cloud voice provider and every online dictation engine is hidden and blocked, so the text you read, your recordings and your dictated text stay on the Mac.
- Per organization: set the managed preference `LocalOnly` to true in the domain `io.github.andresvourakis.lyssna`, for example with a configuration profile from your MDM. This overrides the user's setting, and the menu shows it as set by the organization.

Local-only mode does not change the audio cache or the dictation history. To keep no audio on disk either, also set `cache = false` in the config file; to keep no dictated text, set `history_days = 0` under `[dictation]`. There is no managed preference for either.

## Removing everything

The uninstall script with `--purge` deletes the app and its four folders (`~/.config/lyssna`, `~/Library/Application Support/Lyssna` with the dictation history, dictionary, models and meetings, `~/Library/Caches/Lyssna` and `~/Library/Logs/Lyssna`); see [docs/INSTALL.md](docs/INSTALL.md). API keys stay in the Keychain until removed in **Settings > API Keys** before uninstalling, or deleted in Keychain Access (items named "Lyssna API key").

## On Windows

The Windows app reads, dictates and connects the same way as the Mac app, and makes the same network requests (see [What leaves the Mac](#what-leaves-the-mac)). These are the differences.

**Where it keeps its data.** Settings are in `%APPDATA%\Lyssna`, everything else in `%LOCALAPPDATA%\Lyssna`. Both folders are in your Windows user profile. How long each item is kept is the same as on the Mac.

| Data | Where on Windows |
| ---- | ---------------- |
| Settings | `%APPDATA%\Lyssna\config.toml` |
| Dictation history | `%LOCALAPPDATA%\Lyssna\dictation\history.json` |
| Failed dictation recordings | `%LOCALAPPDATA%\Lyssna\dictation\failed\` |
| Dictionary | `%LOCALAPPDATA%\Lyssna\dictation\vocabulary.json` |
| Dictation models, speaker models and Swedish models | `%LOCALAPPDATA%\Lyssna\dictation\models\` |
| Meeting recordings and transcripts | `%LOCALAPPDATA%\Lyssna\meetings\` |
| Local voice model | `%LOCALAPPDATA%\Lyssna\kokoro\` |
| Usage counter | `%LOCALAPPDATA%\Lyssna\usage.json` |
| Audio cache | `%LOCALAPPDATA%\Lyssna\Cache\` |
| Logs | `%LOCALAPPDATA%\Lyssna\Logs\lyssna.log` |
| API keys | Windows Credential Manager, one generic credential per provider, named `io.github.andresvourakis.lyssna/` followed by the provider (`inworld`, `cartesia`, `elevenlabs`, `openai`, `anthropic`). Windows encrypts it for your account and keeps it on this PC. |

**Downloads.** The Windows app downloads the same files as an Apple silicon Mac, from the same places, and checks each one against a fixed SHA-256 hash: the Kokoro voice (about 210 MB) from the kokoro-onnx project's releases on GitHub, and the Parakeet speech model and the S1-mini cleanup model (about 1.1 GB) from huggingface.co and its download network (hosts under `cdn.hf.co`). Each is downloaded once, the first time it is needed. If you add Swedish, its models (about 850 MB) come from huggingface.co in the same way. The Windows system voice is built into Windows, and Lyssna downloads nothing for it.

**Selected text.** Lyssna asks the front app for the selection through Windows UI Automation. If the app does not offer it, Lyssna saves the clipboard, sends Ctrl+C, reads the copied text, and about half a second later puts the saved clipboard back, unless something else changed it in the meantime. It never sends Ctrl+C to a console or terminal window, where Ctrl+C can stop the running program. If nothing is selected, Lyssna reads whatever text is on the clipboard.

**Pasting dictated text.** As on the Mac, Lyssna puts the text on the clipboard, presses Ctrl+V and puts the previous clipboard back afterwards. The dictated text carries the clipboard formats that keep it out of the Windows clipboard history (Win+V), out of cloud clipboard sync, and away from clipboard tools that follow that convention. When no text field is in front, the text is left on the clipboard as a normal entry for you to paste.

**Learning corrections.** Right after a paste, Lyssna reads the text field it pasted into through UI Automation, with the same limits as on the Mac. It never reads console or terminal windows.

**Keys and mouse.** Windows needs no Accessibility permission. Lyssna watches the keyboard and the mouse with standard Windows hooks. The keyboard hook takes Lyssna's hotkeys and the dictation keys for itself and passes every other key through unchanged. The mouse hook only notices drags and double-clicks and never blocks anything. Keys and mouse movements are not stored or logged.

**Microphone.** Windows does not ask each desktop app for the microphone. Lyssna can use it when microphone access, and microphone access for desktop apps, are on in **Settings > Privacy & security > Microphone**. The microphone is on only while you dictate or record a meeting, and the Windows microphone indicator shows only then.

**Meeting notes.** On Windows a meeting records the microphone and the computer's sound. The computer's sound is recorded with Windows' application loopback capture, which leaves out Lyssna's own read-aloud voice. It needs Windows 10 version 2004 or later; on older versions only the microphone is recorded. Windows asks no permission for the computer's sound and shows no indicator for it, so the tray icon's red dot is the sign that a meeting records. To offer to record a call, Lyssna checks every 2 seconds which apps are recording from a microphone, through Windows' list of audio sessions; it reads only their names, never their sound. Everything else about meetings is the same as on the Mac, and nothing is sent anywhere.

**Start at login.** Only if you turn on **Settings > Start at Login**. Lyssna then adds a value named `Lyssna`, with the path of `Lyssna.exe`, under `HKEY_CURRENT_USER\Software\Microsoft\Windows\CurrentVersion\Run`.

**The command line.** `lyssna-cli.exe` talks to the app through a named pipe. The app writes a random key to `%LOCALAPPDATA%\Lyssna\lyssna.pipe`, and both sides must prove they know it before any request, so only your own account can control the app.

**Enforcing local-only.** Per user, turn on **Settings > Keep Everything on This PC**, or set `local_only = true` at the top of `%APPDATA%\Lyssna\config.toml`. Per organization, set the DWORD value `LocalOnly` to 1 under `Software\Policies\Lyssna`, for example with Group Policy. The value in `HKEY_LOCAL_MACHINE` wins over the one in `HKEY_CURRENT_USER`. Users cannot turn it off.

**Removing everything.** The Windows uninstall script with `LYSSNA_PURGE=1` deletes the app, both folders and the API keys Lyssna saved in Credential Manager; see [docs/INSTALL.md](docs/INSTALL.md). Without it, the folders and keys stay. You can also delete the two folders by hand, and the keys in Control Panel > Credential Manager > Windows Credentials.
