# Using Lyssna

How to use Lyssna day to day: reading aloud, dictation, meeting notes, voices and languages. To install it, see [INSTALL.md](INSTALL.md).

## First launch

A setup window walks you through it: allow Accessibility (on the Mac), choose a voice, allow the microphone and download the speech models. The free voice and the speech models download once (about 1.4 GB in total) and then work offline.

<img src="images/setup.png" alt="The Lyssna setup window" width="480">

You can open this window again with **Setup…** in the Lyssna menu: the menu bar icon on the Mac, or the Lyssna icon by the clock on Windows.

## Using it

Select text and a small play button appears just above the selection. Click it, or use the hotkey.

| Action                   | Mac           | Windows                          |
| ------------------------ | ------------- | -------------------------------- |
| Read the selected text   | ⌃⌥S           | Ctrl+Alt+S                       |
| Pause / resume           | ⌃⌥Space       | Ctrl+Alt+Space                   |
| Stop                     | ⌃⌥X           | Ctrl+Alt+X                       |
| Next / previous sentence | ⌃⌥→ / ⌃⌥←     | Ctrl+Alt+Right / Ctrl+Alt+Left   |
| Faster / slower          | ⌃⌥= / ⌃⌥-     | Ctrl+Alt+= / Ctrl+Alt+-          |
| Play button on / off     | ⌃⌥B           | Ctrl+Alt+B                       |
| Paste last dictation     | ⌃⌥V           | Ctrl+Alt+V                       |
| Start / stop a meeting   | ⌃⌥M           | Ctrl+Alt+M                       |

If nothing is selected, Control-Option-S (Ctrl+Alt+S) reads the clipboard instead. On Windows the hotkeys use the left Alt key; AltGr does not count as Alt.

**The player.** While Lyssna reads, a small floating player shows progress and lets you pause, skip by sentence and change speed. Drag it anywhere. Its tuck button sends it to the edge of the screen as a slim capsule; hover the capsule to get the controls back.

**The menu.** Click the Lyssna icon for the same controls, plus the voice, the speed and **Settings**. On the Mac the icon is in the menu bar. On Windows it is by the clock, and it may be hidden behind the small arrow there. One line in the menu always tells you where your text goes: "Text stays on this Mac" (or "on this PC") or, for example, "Text is sent to Inworld".

**The squiggle.** When nothing plays, the wave from the Lyssna logo waits on the edge of the screen. Hover it to dictate, read the selection or open the history.

<details>
<summary><strong>From the terminal</strong></summary>

The same commands drive the running app:

```bash
alias lyssna=/Applications/Lyssna.app/Contents/MacOS/Lyssna   # app install; from source it is `uv run lyssna`

lyssna "Read this sentence."
cat notes.md | lyssna -
lyssna article.md
lyssna pause | stop | next | prev | status
lyssna speed 1.5
lyssna doctor        # checks keys and permissions, then does a test reading
```

On Windows the command is `lyssna-cli.exe` in the folder Lyssna is installed in (`%LOCALAPPDATA%\Programs\Lyssna` with the one-line installer).

</details>

Hotkeys and other settings live in `~/.config/lyssna/config.toml` on the Mac and in `%APPDATA%\Lyssna\config.toml` on Windows (**Settings > Edit Config File…**). Restart Lyssna after changing hotkeys.

## Dictate

Click where you want the text, hold **fn**, speak, and let go. Lyssna types what you said, cleaned up: filler words and false starts removed, punctuation and capitals added, lists turned into lists. For a longer dictation, press **Space** while holding fn and let go of both: Lyssna keeps listening until you press fn again, and Escape cancels (Undo in the notice brings the recording back).

macOS also uses fn as the Globe key. Set **System Settings > Keyboard > Press Globe key to** to **Do Nothing**, or the emoji picker opens each time you dictate.

**On Windows**, hold **Ctrl+Win** (either Ctrl key and either Windows key) instead of fn, speak, and let go. For a longer dictation, press **Space** while holding Ctrl+Win and let go of all three, or tap Ctrl+Win twice quickly. Lyssna keeps listening until you press Ctrl+Win again, and Escape cancels.

**On your computer by default.** Speech to text runs on the Parakeet model and the cleanup on S1-mini by Superwhisper. They download once (about 1.1 GB) and then work offline. Your voice and your text stay on your computer.

**In the cloud, with your own keys.** If you dictate many names or unusual words, cloud engines do better: OpenAI or Inworld for speech to text and Claude Haiku for the cleanup. Paste your keys in **Setup…**. You pay the providers directly.

**The dictionary.** When you fix a name right after a dictation, Lyssna learns the spelling and gets it right the next time. You can add and remove words yourself in **Dictionary**, the third section of the window that **History…** or **Meetings…** in the menu opens.

**History.** **History…** in the menu lists what you dictated, searchable, for 30 days.

## Meeting notes

Choose **Start Meeting** in the Lyssna menu, or press Control-Option-M (Ctrl+Alt+M on Windows). Before the first meeting, Lyssna reminds you to tell the others you are recording and gives you a message to paste in the call's chat. The first time, it also downloads two small speaker models (about 36 MB).

While it records, the pill itself becomes the meeting capsule: a red dot, a wave that moves with the sound and a stop button. Point at the stop button to see the running time. Stop with that button, with **Stop Meeting** in the menu or with the hotkey. Lyssna also stops by itself after 10 minutes with nobody talking, or after 3 hours. It then writes the transcript on your computer, which takes a few minutes.

**Meetings…** in the menu opens the Meetings window: your meetings by day, and each transcript with the speaker and time above every turn. Your microphone is "Me" and the others are "Speaker 1", "Speaker 2" and so on. Lyssna does not know their names; click a speaker to rename it everywhere in that meeting. **Copy transcript** copies it as text, and **Export…** saves it as Markdown or plain text.

Lyssna records your microphone and the computer's sound, and leaves its own read-aloud voice out. On the Mac that needs macOS 14.2 or later and the System Audio Recording permission. On Windows it needs Windows 10 version 2004 or later, and there is nothing to allow. When a call app such as Zoom, Teams or a browser uses the microphone, Lyssna asks if you want to record the call, and it stops a meeting it recorded during a call when the call ends; it reads only the app's name, never its sound, and you turn this off with **Settings > Ask to Record Calls**. **Settings > Hide Pill During Meetings** tucks the recording capsule into the screen edge until the pointer comes near it. The speaker labels are less accurate when many people talk over each other, and when you use speakers instead of headphones.

## Voices

The default voice is **Kokoro**, a free model that runs on your computer. It needs no account and no key, it downloads once (about 210 MB), and after that it works offline. Pick between eight English voices (US and UK) under **Voice**. With Swedish added (see [Languages](#languages)), Swedish text is read in a Swedish voice, Saga or Erik, which you also pick under **Voice**.

If you want a cloud voice, bring your own API key and pay the provider directly. Choose it under **Voice Provider** and paste the key.

| Voice provider      | What you need               | Rough price per 1M characters |
| ------------------- | --------------------------- | ----------------------------- |
| Kokoro (default)    | Nothing                     | Free                          |
| macOS system voice  | Nothing                     | Free                          |
| Windows system voice | Nothing                    | Free                          |
| Inworld TTS-2       | Key from platform.inworld.ai | $25                          |
| Inworld TTS-2 Flash | The same Inworld key        | $15                           |
| Cartesia Sonic      | Key from play.cartesia.ai   | $50                           |
| ElevenLabs          | Key from elevenlabs.io      | $100 (eleven_v3)              |
| OpenAI TTS          | Key from platform.openai.com | $12 (gpt-4o-mini-tts)        |

A heavy reader (roughly five hours of listening a month) pays a few dollars a month with Inworld or OpenAI. Prices change; check the provider. For a quality and price comparison, see [VOICES.md](VOICES.md).

## Languages

Lyssna installs English. Swedish is an add-on. To add it, choose **Supported Languages…** in the Lyssna menu, or the **Languages** button in **Setup…**, then **Add Swedish**. It is one download of about 850 MB, and after that it works offline. Lyssna also offers it once, with a small message, if it notices Swedish being spoken or read while Swedish is not added.

Once Swedish is added, dictation and meeting notes understand Swedish and English without a switch. A small model hears which language each dictation is in, and each piece of a meeting. Reading aloud uses a Swedish voice when the text is Swedish.

Swedish dictation is rougher than English. Filler words are removed, but the text is not polished, because the cleanup model only knows English. Lists, the dictionary's corrections and learning from your corrections do not work in Swedish yet. A recording that mixes Swedish and English in one go can lose the English part.

The Swedish models run on your computer and come from Hugging Face. **KB-Whisper small** by KBLab, the National Library of Sweden's lab (Apache-2.0), writes Swedish speech. **Whisper tiny** by OpenAI (MIT) tells the languages apart. **Supertonic 3** by Supertone reads Swedish aloud. It is licensed under the BigScience OpenRAIL-M licence, which lists uses the voice may not be put to. Its [LICENSE](https://huggingface.co/Supertone/supertonic-3/blob/main/LICENSE) file is downloaded next to the model. Saga and Erik are Lyssna's names for Supertonic's F1 and M1 voices.

Removing Swedish in the same place asks first, then deletes its files from the computer.
