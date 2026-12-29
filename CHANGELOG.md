# Changelog

## 0.6.6

- On the Mac, dictation no longer stops working after AirPods or another
  Bluetooth headset has been connected and removed. Until now the
  microphone could stay silent until Lyssna was restarted. Lyssna now reads
  the microphone directly, and when the input changes just as a recording
  starts, it records from the new one.

## 0.6.5

- On the Mac, a dictation with AirPods or another Bluetooth headset no
  longer ends with nothing written. The microphone could start without
  giving any sound, and Lyssna dropped the recording without a word. Lyssna
  now notices within a second and starts the microphone again. If no sound
  comes at all, it says "The microphone stopped. Check your sound input."

## 0.6.4

- Reading aloud now pauses where the text does, on the Mac and on Windows.
  A title, each item in a list and each line that stands alone is read as
  its own sentence, with a short silence after it. Before, a list without
  full stops was read as one run and could be cut in the middle of an item.
- On the Mac, text selected in Chrome keeps its line breaks. Chrome hands a
  selection to Lyssna as one run of text, so titles and list items arrived
  glued together. Lyssna now reads the selection line by line.

## 0.6.3

- On the Mac, dictation works again after AirPods or another Bluetooth
  headset connects and disconnects. Before, Lyssna could keep showing "The
  microphone could not start" until you restarted it.

## 0.6.2

- Setting up dictation on this computer works again, on the Mac and on
  Windows. Since mid-December the download of the speech model stopped with
  "Model download failed (the server answered 404)". Adding Swedish failed
  the same way. If dictation already works for you, nothing changes.

## 0.6.1

- The play button now appears after selecting text in Google Docs and in a
  PDF previewed in Google Drive, on the Mac. Both pages draw their own
  highlight and did not tell Lyssna that anything was selected.
- On the Mac, a dictation is now pasted into terminals such as Ghostty.
  Before, it was only copied and you had to press Cmd+V.

## 0.6.0

- Swedish can be added as a supported language, on the Mac and on Windows.
  Lyssna still installs English only. To add Swedish, choose Supported
  Languages… in the menu, or the Languages button in Setup, then Add Swedish.
  It is one download of about 850 MB. Once it is added, dictation and meeting
  notes understand Swedish and English without a switch. A small model hears
  which language each dictation, and each piece of a meeting, is in. Reading
  aloud uses a Swedish voice, Saga or Erik, when the text is Swedish.
- Swedish dictation is rougher than English. Filler words are removed, but
  the text is not polished, because the cleanup model only knows English.
  Lists, the dictionary's corrections and learning from your corrections do
  not work in Swedish yet. A recording that mixes Swedish and English in one
  go can lose the English part.
- Removing Swedish asks first, then deletes its files from the computer.
- If Lyssna notices Swedish being spoken or read while Swedish is not added,
  it shows one small message that offers to add it. It does not show it
  again.
- The Swedish models run on your computer and download once from Hugging
  Face: KB-Whisper small by KBLab at the National Library of Sweden for
  Swedish speech, Whisper tiny to tell the languages apart, and Supertonic 3
  by Supertone for the Swedish voice. Supertonic 3's licence sets rules for
  what the voice may not be used for. Its LICENSE file is downloaded next to
  the model.
- When Lyssna reads aloud, it prepares the first sentence before the later
  ones, so reading can start sooner.
- The player's voice button shows the voice that is reading.

## 0.5.2

- Messages such as "Call in Zoom. Record it?" now appear next to the pill,
  wherever it sits: beside it on a side of the screen, above it on the bottom
  edge, and above the player while something is being read. Before, they
  could appear at the bottom of the screen, far from the pill.
- A click on the meeting capsule no longer opens the read-aloud player.
- Setup, the recording reminder and What's New no longer open with a blue
  box around their main button on a Mac.

## 0.5.1

- The meetings list no longer stops responding after you delete a meeting.
  On a Mac, after you used a meeting's right-click menu, clicking another
  meeting did nothing until you restarted Lyssna.
- The wave in the meeting capsule has the theme's colour again, as the
  dictation capsule's wave does.

## 0.5.0

- Meeting notes. Lyssna records a meeting and writes down who said what. It
  records your microphone and the computer's sound on your own computer, so
  no bot joins the call. Start and stop with Control-Option-M on a Mac or
  Ctrl+Alt+M on Windows, or with Start Meeting in the menu. The transcript is
  written on your computer, and Meetings… in the menu opens it. When a call
  app uses the microphone, Lyssna asks if you want to record the call.
  Recording the computer's sound needs macOS 14.2 or later, or Windows 10
  version 2004 or later.
- Themes. Choose Orange, Pink, Green, Yellow or Classic under Theme in the
  menu. Classic is the look Lyssna had before.
- One window. Dictations, meetings and the dictionary are now in one window,
  with a switch at the top.
- Setup has a Meetings tab, with the microphone, the computer's sound, the
  speech models and the meeting shortcut.
- The play button also appears for text you select in a meeting transcript.
- Lists you dictate as "number one, number two" are now typed as numbered
  lists. Before, Lyssna typed them as one paragraph.
- When the player is docked at the edge of the screen, it is a plain bar that
  fills up as Lyssna reads.
- The support line in History now reads "Lyssna is free and maintained by one
  person."

## 0.4.1

- On the Mac, the pill, the play button and the messages stay on every
  desktop, including full-screen apps, after macOS rebuilds their window (for
  example when a display changes). Before, they could get stuck on one
  desktop.
- When the microphone stops during a dictation and nothing was recorded,
  Lyssna shows "The microphone stopped. Check your sound input." Before, the
  dictation ended without a message.

## 0.4.0

- Lyssna for Windows 10 and 11 (64-bit). Select text and hear it read; hold
  Ctrl+Win and speak to dictate. Everything runs on the PC. The install guide
  is in docs/INSTALL.md.
- The Mac app has a rebuilt interface, shared with the Windows app. It looks
  and behaves as before. It needs macOS 14 or later, on Apple silicon and on
  Intel Macs.
- The voice on the Mac sounds cleaner. If you already use it, Lyssna
  downloads the new voice file once, in the background, and keeps reading
  with the old one until it is ready.
- The Support Lyssna row in the menu, the line in History and the line in
  What's New now show. They were hidden in 0.3.0 to 0.3.2 because the
  website's address was missing from the app.

## 0.3.2

- Retry a failed dictation. When a dictation fails, for example because an
  online engine did not answer, the message has a Retry button, and the
  dictation stays in History for 24 hours with its own Retry button, so you
  do not have to speak again. Only failed recordings are saved, and only
  until they are retried, deleted or 24 hours old.
- Paste Last Dictation (⌃⌥V, also in the menu) pastes your latest dictation
  again, for when it did not land or landed in the wrong place. If the latest
  one failed, it retries it first.
- Messages appear next to the wave when it is docked on the left or right
  edge of the screen.

## 0.3.1

- The full player moves freely when you drag it. It no longer docks when it
  comes near a screen edge; use its tuck button for that.

## 0.3.0

- Dictation. Hold fn and speak, and Lyssna types what you said, cleaned up,
  wherever your cursor is. Press Space while holding fn to keep going
  hands-free. It runs on your Mac by default (Parakeet for speech, S1-mini by
  Superwhisper for the cleanup, a one-time 1.1 GB download). Online engines
  with your own keys are optional: OpenAI or Inworld for speech, Claude Haiku
  for the cleanup.
- A dictionary that learns: fix a name right after a dictation and Lyssna
  spells it right next time. Turn it off with `auto_learn = false`.
- A History window with what you dictated (kept 30 days by default) and the
  dictionary.
- A quiet way to support Lyssna, in three places you open yourself: a Support
  Lyssna row in the menu, a line under the totals in the History window (once
  you have dictated 1,000 words), and a line in the new What's New window.
  Nothing pops up. The links stay hidden until the website has an address
  (`SITE_URL` in `lyssna/support.py`).
- After an update the menu offers a What's New row with the highlights of that
  version. It stays until you open it once, and a first install never shows it.
- The setup window has a dictation step: the microphone, the Globe key
  setting, the model download, or your OpenAI and Anthropic keys, each checked
  with a request that costs nothing.
- The play button also appears in programs that copy what you select instead
  of reporting it, such as terminal apps. It then reads the clipboard.
- The play button no longer appears after a screenshot drag or other gestures
  that select nothing. It shows only when the app reports a new selection or
  copies what you select. Chrome, Slack and other apps that keep this
  information off are asked once to turn it on. An app that still reports
  nothing gets no button; Read Selection (Control-Option-S) works there.
- Launch no longer waits for the Keychain. After an update macOS may ask for
  your password before Lyssna can read its saved keys; the menu bar icon now
  appears at once, and your chosen voice is kept while the question is open.
- New name: Speechy is now Lyssna. On first launch Lyssna picks up the Speechy
  settings, usage figures and audio cache, so nothing needs to be set up again.
- A free voice that runs on your Mac (Kokoro) is now the default. No account or
  key needed; it downloads once (about 140 MB) and then works offline.
- A setup window on first launch: allow Accessibility, choose a voice, try it.
  Open it again from the menu with Setup….
- API keys are stored in the macOS Keychain. Keys already in the config file are
  moved there once.
- The audio cache has a size limit (500 MB by default). The audio played longest
  ago is deleted first.
- A one-line installer and updater, plus an uninstaller.
- Local-only mode: Settings > Keep Everything on This Mac hides and blocks every
  cloud voice and online dictation engine. Organizations can enforce it with a
  managed preference.
- The menu shows where your text goes with the current voice.
- The menu has two sections, Listen and Dictate, and each engine picker lists
  what runs on this Mac apart from the online engines. Pause, Stop and the
  sentence controls show only while Lyssna reads.
- The setup window matches the menu: a Listen / Dictate switch, the same three
  steps on each (permission, voice or engine, try it), and a Done button that
  stays in view at the bottom.
- When nothing plays, the pill rests at the screen edge as the wave from the
  Lyssna logo instead of a plain capsule.
- The resting wave hides until the cursor comes near its spot on the screen
  edge, then slides in. Turn it off with Settings > Auto-hide Squiggle.
- The resting wave waves now and then: about every 10 seconds a ripple runs
  along it while it sits in view. Not with Reduce Motion on in the system
  settings. Turn it off with Settings > Squiggle Wave (or `ui.wave = false`).
- The OpenAI voice provider accepts a custom `base_url`, for company gateways.
- License changed to GPL-3.0-or-later, because the local voice bundles GPL
  components.
- A shorter menu: Read Selection, Read Clipboard, Voice Provider, a Settings
  submenu and About Lyssna. When Accessibility is missing, the menu starts with
  Allow Accessibility Access….
- Saved API keys can be removed from Settings > API Keys.
- The audio cache can be turned off with `cache = false` in the config file.
- When Lyssna has to copy the selection with Command-C, it now puts the whole
  previous clipboard back (rich text, images, files), and an empty clipboard
  stays empty.
- The log never contains the text being read or a provider's error message. A
  failed reading logs the provider, the error type, the HTTP status and a length.
- The usage line appears only when a paid voice was used this month. Free voices
  are not counted, and only the last 12 months are kept.
- The installer checks for macOS 14 on Apple silicon and macOS 13 on Intel.

## 0.2.0

- Voice picker for engines that offer several voices.
- Intel build.
- Stable code signing, so macOS keeps the Accessibility grant across updates.
- The play button now appears only after a real text selection.

## 0.1.0

- First version: read the selection with a hotkey, floating player, menu bar
  controls, command line tool, several voice engines.
