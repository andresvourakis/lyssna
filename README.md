<p align="center">
  <img src="docs/images/header.png" alt="Lyssna. Get more done by talking and listening. Free and open source for Mac and Windows. Everything runs on your computer. Beside the text, an email being dictated, an article being read aloud and a meeting transcript.">
</p>

<p align="center">
  <a href="https://github.com/andresvourakis/lyssna/releases/latest"><img src="https://img.shields.io/github/v/release/andresvourakis/lyssna?label=download&labelColor=22302B&color=FF7A3D" alt="Download the latest release"></a>
  <img src="https://img.shields.io/badge/price-free-EEEAE3?labelColor=22302B" alt="Free">
  <img src="https://img.shields.io/badge/license-GPL--3.0-EEEAE3?labelColor=22302B" alt="License: GPL-3.0">
  <img src="https://img.shields.io/badge/macOS-Apple%20silicon%20and%20Intel-EEEAE3?labelColor=22302B" alt="macOS, Apple silicon and Intel">
  <img src="https://img.shields.io/badge/Windows-10%20and%2011-EEEAE3?labelColor=22302B" alt="Windows 10 and 11">
</p>

Lyssna types what you say, reads text aloud and writes down your meetings. Free, on your own computer.

**[Download for Mac and Windows](https://lyssnaapp.com/?utm_source=github&utm_medium=referral&utm_campaign=readme)** · [Latest release](https://github.com/andresvourakis/lyssna/releases/latest) · [Install guide](docs/INSTALL.md)

### Dictation

Hold **fn** on a Mac, or **Ctrl+Win** on Windows, and talk. Lyssna types what you said, cleaned up, wherever your cursor is.

<img src="docs/images/feature-dictation.png" alt="Dictation. You say: um so can you send me the report by Thursday, no wait, Friday. Lyssna types into the email: Can you send me the report by Friday?">

### Read aloud

Select text in any app and press **Control-Option-S** (**Ctrl+Alt+S** on Windows). A natural voice reads it to you. The default voice, Kokoro, downloads once (about 210 MB) and then works offline.

<img src="docs/images/feature-read-aloud.png" alt="Read aloud. Three sentences of an article are selected, and Lyssna's reading card plays them, sentence 3 of 9.">

### Meeting notes

Press **Control-Option-M** (**Ctrl+Alt+M** on Windows) to record a call on your computer. Lyssna writes down who said what, and no bot joins the call.

<img src="docs/images/feature-meetings.png" alt="Meeting notes. Lyssna's Meetings window shows the transcript of a project check-in, with the speaker and the time above each turn.">

### Also in Lyssna

- One window for your dictations, meetings and dictionary.
- Themes in Orange, Pink, Green or Yellow, or Classic for the original look.
- English, and Swedish as an add-on from **Supported Languages…** in the menu. Swedish dictation is rougher than English.
- Cloud voices and engines with your own API keys, if you want them. You pay the provider directly.
- Works in any app where you can select or type text, such as browsers, mail, PDFs, Slack and the terminal.
- Open source under GPL-3.0.

## Install

**Mac** (macOS 14 or later). Paste this into Terminal and press Return:

```bash
curl -fsSL https://raw.githubusercontent.com/andresvourakis/lyssna/main/scripts/install.sh | sh
```

**Windows** (10 or 11, 64-bit). Paste this into PowerShell and press Enter:

```powershell
irm https://raw.githubusercontent.com/andresvourakis/lyssna/main/scripts/install.ps1 | iex
```

Each line downloads the latest version, checks it and opens Lyssna. Run it again any time to update. To download by hand, see [docs/INSTALL.md](docs/INSTALL.md).

## Privacy

Everything runs on your computer by default, and your voice and text stay there. There is no account, no analytics and no telemetry. Full details are in [PRIVACY.md](PRIVACY.md).

## More

- [Using Lyssna](docs/USING.md). Every hotkey, the player, dictation, meeting notes, voices and languages.
- [Install guide](docs/INSTALL.md). Manual download, first launch and uninstall.
- [Choosing a voice](docs/VOICES.md). The cloud voices compared on quality and price.
- [Troubleshooting](docs/TROUBLESHOOTING.md). Common problems, and settings for work computers.
- [Building Lyssna](docs/BUILDING.md). Build from source, and a short tour of the code.
- [Changelog](CHANGELOG.md), [contributing](CONTRIBUTING.md) and [third-party notices](THIRD_PARTY_NOTICES.md).

## About

I built Lyssna because I wanted to listen to long articles and AI answers while I work, without paying for another subscription. Lyssna is Swedish for "listen" (say "LISS-nah").

Lyssna is free. If it helps you, you can [♥ Support Lyssna](https://lyssnaapp.com/?support=1&utm_source=github&utm_medium=referral&utm_campaign=readme).

Write to [hello@lyssnaapp.com](mailto:hello@lyssnaapp.com) with questions or ideas, or [open an issue](https://github.com/andresvourakis/lyssna/issues).

## License

Lyssna is licensed under the GNU General Public License, version 3 or later. See [LICENSE](LICENSE). The app bundles components under their own licenses; see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

Lyssna is not affiliated with any other product or company of the same name.
