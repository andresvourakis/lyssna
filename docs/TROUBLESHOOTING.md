# Troubleshooting and work computers

## Troubleshooting

**The hotkey does nothing (Mac).** Lyssna does not have Accessibility access. The menu bar icon shows a warning and the menu has **Allow Accessibility Access…**. Turn on Lyssna in System Settings > Privacy & Security > Accessibility, then relaunch it. If it is already on after an update, turn it off and on again, or remove Lyssna with the minus button and add it back.

**"Windows protected your PC" after a manual download on Windows.** The app is not signed, so Windows SmartScreen warns about it. Click **More info**, then **Run anyway**.

**"Lyssna is damaged and can't be opened" after a manual download.** The app is not damaged. Click Cancel, then paste `xattr -dr com.apple.quarantine /Applications/Lyssna.app` into Terminal and open Lyssna again. macOS shows this for downloaded apps that are not notarized by Apple, which needs a paid Apple developer membership. The one-line installer avoids the message.

**Holding fn opens the emoji picker.** Set **System Settings > Keyboard > Press Globe key to** to **Do Nothing**. The setup window has a button that opens that page.

**Dictation types nothing.** On the Mac, check that Lyssna may use the microphone in System Settings > Privacy & Security > Microphone. On Windows, check that microphone access and desktop apps' access to the microphone are on in Settings > Privacy & security > Microphone. When no text field is in front, the text is left on the clipboard instead; press Command-V (Ctrl+V on Windows) to paste it.

**The transcript only has my voice (Mac).** Lyssna cannot record the computer's sound. Turn on Lyssna under System Settings > Privacy & Security > Screen & System Audio Recording, in the System Audio Recording Only list, or use the computer sound row in **Setup…**. It needs macOS 14.2 or later. On Windows, recording the computer's sound needs Windows 10 version 2004 or later.

**Where is the log?** In the Lyssna menu, **Settings > Open Log**. The file is `~/Library/Logs/Lyssna/lyssna.log` on the Mac and `%LOCALAPPDATA%\Lyssna\Logs\lyssna.log` on Windows. Include the relevant lines when you [open an issue](https://github.com/andresvourakis/lyssna/issues).

## For work computers

- **Keep everything on this computer.** Turn on **Settings > Keep Everything on This Mac** (**Keep Everything on This PC** on Windows), or set `local_only = true` in the config file. Every cloud voice and every cloud dictation engine is hidden and blocked.
- **Enforce it.** On a Mac, an administrator can set the managed preference `LocalOnly` to true in the domain `io.github.andresvourakis.lyssna` (for example with a configuration profile from your MDM). On Windows, an administrator can set the DWORD value `LocalOnly` to 1 under `Software\Policies\Lyssna` in `HKEY_LOCAL_MACHINE` or `HKEY_CURRENT_USER` (for example with Group Policy). Users cannot turn it off.
- **Company OpenAI gateway.** If your company provides an OpenAI-compatible endpoint, set `base_url` under `[openai]` in the config file (for example `base_url = "https://gateway.example.com/v1"`; it must be https) and add the key your company gave you. Reading and dictation with OpenAI both use it, and the menu lines name that host as the place your text and speech go.
