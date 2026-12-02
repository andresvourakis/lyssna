"""Application core: owns the Reader and the dictation session and exposes every user action
once, so the menu bar, hotkeys, floating UI, and the CLI socket all drive the same thing.

Reading and dictation exclude each other: starting a dictation pauses a reading (it stays
paused afterwards), and while a dictation records or works the read actions only say so.
A meeting being recorded excludes neither: dictation opens a microphone reader of its own next
to the meeting's (the Mac gives each its own copy of the sound), and reading aloud goes on.

Observers get a fresh Status (or DictationStatus, or Notice) on every change, on whatever
thread produced it; UI observers must hop to the main thread themselves.

The saved API keys are read once at launch on a background thread (see keystore.py: that read
can wait on a macOS password prompt). Until it lands, every question the menu and the windows
ask here answers as if the key were there, and nothing is decided from it: the launch check
that moves an engine without a key to the voice on this Mac waits for the real answer."""

from __future__ import annotations

import dataclasses
import logging
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass

from . import config, host, keystore, languages, migrate, policy, usage
from .cache import AudioCache, cache_enabled
from .dictation import cleaners, transcribers
from .dictation import models as dictation_models
from .dictation.session import DictationSession
from .dictation.types import DictationResult, DictationStatus
from .host import capture  # lyssna.mac.capture on the Mac, lyssna.win.capture on Windows
from .meeting.calls import CallRules
from .meeting.session import MeetingSession, MeetingStatus
from .menu import dictation_privacy, voice_row_label
from .player import Reader, Status
from .providers import (
    REGISTRY,
    SupertonicProvider,
    allowed,
    effective_provider,
    get_provider,
    kokoro,
    language_for_reading,
    local_fallback,
    supertonic,
)
from .providers.base import error_summary
from .ui.layout.library import resolve_section  # pure names, no Qt
from .ui.layout.tokens import resolve_theme  # pure numbers and names, no Qt

log = logging.getLogger("lyssna.controller")

SPEED_STEP = 0.1

DICTATING = ("recording", "locked", "working")
_RECORDING = ("recording", "locked")
MIC_SETTINGS_URL = host.MIC_SETTINGS_URL
KEYBOARD_SETTINGS_URL = host.KEYBOARD_SETTINGS_URL
GLOBE_MARKER = "globe-key-hint-shown"  # in STATE_DIR, like the `welcomed` marker

ASK_MIC = "Allow microphone access to dictate"
NO_MIC = "Lyssna can't use the microphone"
OPEN_SETTINGS = "Open Settings"
MODEL_PROGRESS = "Getting the speech model ready, {pct}%"
MODEL_READY = "The speech model is ready. Dictate again."
MODEL_FAILED = "The speech model did not download. Try again."
NO_ENGINE = "Dictation can't run in this install"
GLOBE_HINT = "Set \u201cPress Globe key to\u201d to Do Nothing in Keyboard settings"
BUSY = "Finish dictating first"
RETRY = "Retry"
RETRY_SECONDS = 8.0  # how long the failure toast offers Retry (and, with history off, the recording is kept)
RETRY_BUSY = "Can't retry while dictating."
RECORDING_GONE = "This recording is no longer available."
NOTHING_TO_PASTE = "Nothing to paste yet."
MEMORY_PREFIX = "memory-"  # a failed recording kept in memory only (history off) has an id starting so

# Meetings. The consent reminder window shows the first time ever a meeting starts; after that,
# starting says MEETING_TOLD in a toast that can copy MEETING_CHAT_MESSAGE.
MEETING_CONSENT_MARKER = "meeting-consent-seen"  # in STATE_DIR, like the `welcomed` marker
MEETING_CHAT_MESSAGE = "I'm recording this meeting with Lyssna to take notes. Is that OK with everyone?"
MEETING_TOLD = "Recording. Tell the others."
COPY_MESSAGE = "Copy Message"
MESSAGE_COPIED = "Copied. Paste it in the call's chat."
MEETING_ASK_MIC = "Allow microphone access to record the meeting"
MEETING_BUSY = "Wait until the transcript is written"
MEETING_NO_ENGINE = "Meetings can't run in this install"
MEETING_MODELS_PROGRESS = "Getting the meeting models ready, {pct}%"
MEETING_MODELS_READY = "The meeting models are ready."
MEETING_MODELS_FAILED = "The meeting models did not download. Try again."
START_MEETING = "Start Meeting"
MEETING_KEY = "meeting"  # the toasts about starting a meeting replace each other in place
# Calls (see meeting/calls.py): the offer to record one, and the stop when it ends.
CALL_OFFER = "Call in {app}. Record it?"
RECORD = "Record"
CALL_ENDED = "The call ended, so the meeting was stopped."
CALL_OFFER_SECONDS = 12.0
CALL_KEY = "call"  # the offer and the stop replace each other in place


# Languages (see lyssna/languages.py): the one-time offer when Lyssna hears or is given Swedish.
LANGUAGE_OFFER_HEARD = "This sounds like Swedish. Lyssna can add Swedish."
LANGUAGE_OFFER_TEXT = "This text is Swedish. Lyssna can add a Swedish voice."
ADD_SWEDISH = "Add Swedish"
LANGUAGE_OFFER_KEY = "language-offer"
LANGUAGE_FAILED = "The Swedish models did not download. Try again."
LANGUAGE_SEEN = 3       # the offer looks at the last this many dictations...
LANGUAGE_FLAGGED = 2    # ...and comes when at least this many of them sounded Swedish


@dataclass(frozen=True)
class LanguageState:
    """Where an optional language stands: "absent" (not added), "downloading" (fraction done,
    0..1), "ready", or "error" (with the message for the user)."""

    status: str
    fraction: float = 0.0
    error: str = ""


@dataclass(frozen=True)
class Notice:
    """A short message for the toast at the bottom of the screen, with at most one action."""

    text: str
    action: str = ""                            # the action button's label; "" for none
    on_action: Callable[[], None] | None = None
    seconds: float = 5.0
    key: str = ""  # a notice with the same key as the one on screen replaces it in place (progress)


def key_sections() -> list[str]:
    """Every config section an engine keeps an API key under (voices and dictation)."""
    engines = [*REGISTRY.values(), *transcribers.REGISTRY.values(), *cleaners.REGISTRY.values()]
    return sorted({cls.section() for cls in engines if cls.needs_key})


def open_url(url: str) -> None:
    """Open a System Settings pane (or any URL) without touching our stdio."""
    host.open_target(url)


class Controller:
    def __init__(self):
        self.cfg = config.load()
        self.fell_back_to = ""  # the engine we switched to at launch because the chosen one could not run
        self._provider_checked = False
        self._check_lock = threading.Lock()
        self._key_observers: list[Callable[[], None]] = []
        self._observers: list[Callable[[Status], None]] = []
        cache = AudioCache.from_config(self.cfg)
        cache.trim_in_background()  # once per launch; puts trim again every so often
        self.reader = Reader(self._provider, speed=float(self.cfg.get("speed", 1.0)), cache=cache, on_change=self._changed,
                             provider_for_text=self._provider_for_text)
        self.message: str = ""  # transient user-facing notice (errors, "nothing selected")
        self.extensions: dict[str, Callable[[dict], dict]] = {}  # extra socket commands registered by the app layer
        # The selected text in Lyssna's own active window ("" for none), or None when the
        # selection is another app's; set by the app (ui/own_selection.py), None without one.
        self.own_selection: Callable[[], str | None] | None = None
        self.selection_button_enabled: bool = bool(self.cfg.get("ui", {}).get("selection_button", True))
        self.auto_hide_enabled: bool = bool(self.cfg.get("ui", {}).get("auto_hide", True))
        self.wave_enabled: bool = bool(self.cfg.get("ui", {}).get("wave", True))
        self._keep_dictation_local()
        self._toast_observers: list[Callable[[Notice], None]] = []
        self._dictation_lock = threading.Lock()
        self._last_dictation: tuple[str, str] = ("idle", "")  # (state, message) last seen, so a notice toasts once
        self._watching_models = False
        self._globe_checked = False
        self.push_to_talk = None  # the app's PushToTalk, kept in step with the session (see _dictation_changed)
        # Retry and Paste Last Dictation. All in memory, guarded by _dictation_lock.
        self._retry_target: tuple[str, bool] | None = None  # (entry id, paste) the failure toast's Retry runs
        self._held: tuple[str, object, float] | None = None  # history off: (id, samples, monotonic deadline)
        self._last: tuple[str, str] | None = None  # the latest dictation this run: ("text", text) or ("failed", id)
        # Languages beside English (lyssna.languages). The app sets open_languages (Setup on
        # Languages); language_observers are told the code whenever a language's state changes.
        self.open_languages: Callable[[], None] = lambda: None
        self.language_observers: list[Callable[[str], None]] = []
        self._language_lock = threading.Lock()
        self._language_watching: set[str] = set()
        self._heard_swedish: list[bool] = []  # the last few dictations: did they sound Swedish?
        self.dictation = self._make_dictation()
        # Meetings. The app sets on_meeting_consent (show the reminder window, then call the
        # function it gets) and copy_text (put text on the clipboard).
        self.on_meeting_consent: Callable[[Callable[[], bool]], None] | None = None
        self.copy_text: Callable[[str], None] | None = None
        self._meeting_lock = threading.Lock()
        self._watching_meeting_models = False
        self._meeting_told: set[tuple[int, str]] = set()  # (session, message) already said in a toast
        self.meeting = self._make_meeting()
        self._init_calls()
        keystore.subscribe(self._keys_read)
        keystore.load(key_sections(), first=self._move_keys_to_keychain)
        self._check_provider()  # at once when the answer is known already (no key needed, or cached)
        kokoro.start_upgrade()  # an older install's int8 voice model: fetch the new one quietly
        self._resume_languages()

    # -- API keys at launch ------------------------------------------------------------

    def _move_keys_to_keychain(self) -> None:
        """On the background key thread: the one-time move of keys out of the config file."""
        if migrate.keys_to_keychain():
            self.cfg = config.load()

    def _keys_read(self) -> None:
        """A background Keychain read has landed: make the launch check, then tell the menu."""
        self._check_provider()
        for fn in list(self._key_observers):
            try:
                fn()
            except Exception:
                log.exception("key observer failed")

    def subscribe_keys(self, fn: Callable[[], None]) -> None:
        """fn() is called (on a background thread) whenever saved keys have been read."""
        self._key_observers.append(fn)

    def _check_provider(self) -> None:
        """Once per launch: if the chosen voice cannot run as set up (an online one with no
        key, say), switch to the one on this Mac. Waits for the Keychain's real answer, so a
        slow password prompt never rewrites the provider in the config file."""
        with self._check_lock:
            if self._provider_checked:
                return
            name = self.cfg.get("provider", "")
            if (name in REGISTRY and allowed(name, self.cfg)
                    and get_provider(name, self.cfg).configured(wait=False) is None):
                return  # not known yet: _keys_read calls again when it is
            self._provider_checked = True
            fallback = effective_provider(self.cfg, wait=False)  # the key's answer is known by now
            if fallback != self.cfg.get("provider"):
                log.info("provider %s cannot run as set up; falling back to %s", self.cfg.get("provider"), fallback)
                self.cfg = config.update(provider=fallback)
                self.fell_back_to = fallback

    # -- observation -------------------------------------------------------------

    def subscribe(self, fn: Callable[[Status], None]) -> None:
        self._observers.append(fn)

    def _changed(self, status: Status) -> None:
        snapshot = dataclasses.replace(status)
        if snapshot.error:
            # The message can quote a provider's response, which can echo the text: on screen only.
            log.warning("reading stopped with an error (%d chars, shown on screen, not logged)", len(snapshot.error))
            self.notify(snapshot.error)
            status.error = ""
        for fn in list(self._observers):
            try:
                fn(snapshot)
            except Exception:
                log.exception("observer failed")

    def notify(self, message: str, ttl: float = 3.0) -> None:
        self.message = message

        def clear():
            if self.message == message:
                self.message = ""
        threading.Timer(ttl, clear).start()

    @property
    def status(self) -> Status:
        return self.reader.status

    def status_dict(self) -> dict:
        d = self.reader.status.as_dict()
        d["message"] = self.message
        d["provider_name"] = self.cfg.get("provider")
        d["selection_button"] = self.selection_button_enabled
        d["voice"] = self.current_voice()
        d["voice_download"] = self.voice_download_progress()
        d["dictation"] = self.dictation_status.as_dict()
        d["meeting"] = self.meeting_status.as_dict()
        return d

    # -- config ------------------------------------------------------------------

    def reload_config(self) -> dict:
        self.cfg = config.load()
        return self.cfg

    def _provider(self):
        self.reload_config()
        self._keep_local()  # the config file or the managed preference may have changed since
        self.reader.cache.enabled = cache_enabled(self.cfg)  # `cache = false` applies from the next reading
        return get_provider(self.cfg["provider"], self.cfg)

    def _provider_for_text(self, text: str, first: bool = True):
        """The Swedish voice for one reading when the text is Swedish and Swedish is added and
        downloaded (lyssna.providers.language_for_reading); None for the chosen engine, which
        the reader then gets from _provider. A new reading of Swedish text without Swedish
        added offers it (once ever)."""
        self.reload_config()
        lang, offer = language_for_reading(text, self.cfg)
        if offer and first and callable(getattr(self, "offer_language_for_text", None)):
            try:
                self.offer_language_for_text(text)
            except Exception:
                log.exception("could not offer the language")
        if not lang:
            return None
        self.reader.cache.enabled = cache_enabled(self.cfg)
        provider = SupertonicProvider(self.cfg.get(SupertonicProvider.section(), {}), lang=lang)
        log.info("reading in %s with %s", lang, provider.voice)
        return provider

    def set_provider(self, name: str) -> None:
        """Switch engines and let the new one start any one-time setup (Kokoro downloads its
        voice in the background; a reading asked for meanwhile waits for it). Refuses an
        online engine while local-only mode is on."""
        if name not in REGISTRY:
            raise ValueError(f"unknown provider {name}")
        if not allowed(name, self.cfg):
            raise ValueError(policy.refusal(REGISTRY[name].label))
        self.cfg = config.update(provider=name)
        get_provider(name, self.cfg).prepare(on_error=lambda message: self.notify(message, ttl=6.0))

    def current_transcriber(self) -> str:
        """The speech engine dictation will really use ("" when none can run). Never waits
        for the Keychain: a key not read yet counts as there."""
        return transcribers.effective_transcriber(self.cfg, wait=False)

    def current_cleaner(self) -> str:
        """The cleanup engine dictation will really use; "" when cleanup is off or none can
        run. Never waits for the Keychain: a key not read yet counts as there."""
        return cleaners.effective_cleaner(self.cfg, wait=False)

    def set_transcriber(self, name: str) -> None:
        """Use this speech engine for dictation, and let it start any one-time setup (the
        model on this Mac downloads in the background). Refuses an online engine while
        local-only mode is on."""
        cls = transcribers.REGISTRY.get(name)
        if cls is None:
            raise ValueError(f"unknown speech engine {name}")
        if not transcribers.allowed(name, self.cfg):
            raise ValueError(transcribers.refusal(cls.label))
        self.cfg = config.update(**{"dictation.transcriber": name})
        log.info("dictation speech engine set to %s", name)
        transcribers.get_transcriber(name, self.cfg).prepare(on_error=lambda message: self.toast(Notice(message)))

    def set_cleaner(self, name: str) -> None:
        """Use this cleanup engine for dictation; "" turns cleanup off (fillers and capitals
        only). Refuses an online engine while local-only mode is on."""
        if not name:
            self.cfg = config.update(**{"dictation.cleanup": False})
            log.info("dictation cleanup off")
            return
        cls = cleaners.REGISTRY.get(name)
        if cls is None:
            raise ValueError(f"unknown cleanup engine {name}")
        if not cleaners.allowed(name, self.cfg):
            raise ValueError(cleaners.refusal(cls.label))
        self.cfg = config.update(**{"dictation.cleanup": True, "dictation.cleaner": name})
        log.info("dictation cleanup set to %s", name)
        cleaners.get_cleaner(name, self.cfg).prepare(on_error=lambda message: self.toast(Notice(message)))

    def transcriber_configured(self, name: str) -> bool:
        """Set up to run, without waiting for the Keychain (a key not read yet counts as there)."""
        return transcribers.get_transcriber(name, self.cfg).configured(wait=False) is not False

    def cleaner_configured(self, name: str) -> bool:
        """Set up to run, without waiting for the Keychain (a key not read yet counts as there)."""
        return cleaners.get_cleaner(name, self.cfg).configured(wait=False) is not False

    def local_only(self) -> bool:
        return policy.local_only(self.cfg)

    def local_only_managed(self) -> bool:
        """True when an administrator has forced local-only mode on: the user cannot turn it off."""
        return policy.managed_local_only()

    def set_local_only(self, enabled: bool) -> None:
        """Turn local-only mode on or off (persisted). Turning it on moves off an online engine."""
        if not enabled and self.local_only_managed():
            raise ValueError(f"\"Keep Everything on This {host.DEVICE}\" is set by your organization")
        self.cfg = config.update(local_only=bool(enabled))
        log.info("local-only mode %s", "on" if enabled else "off")
        self._keep_local()

    def _keep_local(self) -> None:
        """If local-only mode is on and the current engine is an online one, switch to the
        local fallback so not one more sentence leaves this Mac."""
        name = self.cfg.get("provider", "")
        if name in REGISTRY and not allowed(name, self.cfg):
            fallback = local_fallback()
            log.info("local-only mode: switching from %s to %s", name, fallback)
            self.set_provider(fallback)
        self._keep_dictation_local()

    def _keep_dictation_local(self) -> None:
        """The same for dictation: with local-only mode on, an online speech or cleanup engine
        in the config is replaced by the one on this Mac."""
        section = self.cfg.get("dictation", {})
        changes = {}
        name = str(section.get("transcriber") or transcribers.LOCAL)
        if name in transcribers.REGISTRY and not transcribers.allowed(name, self.cfg):
            changes["dictation.transcriber"] = transcribers.LOCAL
        name = str(section.get("cleaner") or cleaners.LOCAL)
        if name in cleaners.REGISTRY and not cleaners.allowed(name, self.cfg):
            changes["dictation.cleaner"] = cleaners.LOCAL
        if changes:
            log.info("local-only mode: dictation moves to the engines on this %s (%s)", host.DEVICE, ", ".join(changes))
            self.cfg = config.update(**changes)

    def voice_download_progress(self) -> float | None:
        """Fraction (0..1) of the Kokoro voice downloaded while that download runs, else None."""
        return kokoro.DOWNLOAD.progress()

    def dictation_download_progress(self) -> float | None:
        """Fraction (0..1) of the dictation models downloaded while any of them downloads, else None."""
        active = [d for d in list(dictation_models.DOWNLOADS.values()) if d.active()]
        if not active:
            return None
        total = sum(d.total_bytes for d in active)
        return min(1.0, sum(d.done_bytes for d in active) / total) if total else 0.0

    def privacy_note(self) -> str:
        """One line for the menu saying where the text goes with the current engine."""
        cls = REGISTRY.get(self.cfg.get("provider"))
        if cls is None or not cls.sends_text_off_device:
            return f"Text stays on this {host.DEVICE}"
        return f"Text is sent to {get_provider(cls.name, self.cfg).recipient()}"

    def dictation_privacy_note(self) -> str:
        """One line for the menu saying where speech (and the text, when an online cleaner
        tidies it) goes with the dictation engines that will really run."""
        return dictation_privacy(*self._dictation_recipients())

    def dictation_stays_local(self) -> bool:
        """Whether dictation, with the engines that will really run, sends nothing anywhere."""
        return not any(self._dictation_recipients())

    def _dictation_recipients(self) -> tuple[str, str]:
        """Who receives the speech and who the text, "" for this Mac."""
        name = transcribers.effective_transcriber(self.cfg, wait=False)
        speech_to = ""
        if name and transcribers.REGISTRY[name].sends_audio_off_device:
            speech_to = transcribers.get_transcriber(name, self.cfg).recipient()
        name = cleaners.effective_cleaner(self.cfg, wait=False)
        text_to = ""
        if name and cleaners.REGISTRY[name].sends_text_off_device:
            text_to = cleaners.get_cleaner(name, self.cfg).recipient()
        return speech_to, text_to

    def provider_label(self) -> str:
        cls = REGISTRY.get(self.cfg.get("provider"))
        return cls.label if cls else "?"

    def voices(self) -> list[tuple[str, str]]:
        """(voice id, menu label) pairs the current engine offers; empty when it has no picker."""
        cls = REGISTRY.get(self.cfg.get("provider"))
        return list(cls.voices) if cls else []

    def current_voice(self) -> str:
        cls = REGISTRY.get(self.cfg.get("provider"))
        if cls is None:
            return ""
        return self.cfg.get(cls.section(), {}).get("voice") or cls.default_voice

    def set_voice(self, name: str) -> None:
        """Persist the voice for the current engine. A reading in progress restarts at the
        current sentence with the new voice, staying paused if it was paused."""
        if name not in [v for v, _ in self.voices()]:
            raise ValueError(f"unknown voice {name}")
        if name == self.current_voice():
            return
        cls = REGISTRY[self.cfg["provider"]]
        self.cfg = config.update(**{f"{cls.section()}.voice": name})
        log.info("voice set to %s", name)
        if self.reader.is_active():
            self.reader.restart_from_current()

    def reading_language(self) -> str:
        """"sv" while a reading in progress is read with the Swedish voice, else ""."""
        provider = self.reader.reading_provider()
        return getattr(provider, "lang", "") if getattr(provider, "name", "") == SupertonicProvider.name else ""

    def reading_voices(self) -> tuple[list[tuple[str, str]], str]:
        """([(voice id, label)], current id) for the voice the player shows: the Swedish voices
        ("Female", "Male") while a Swedish reading is in progress, else the chosen engine's."""
        if self.reading_language() == languages.SWEDISH:
            return [(vid, voice_row_label(text, "Swedish")) for vid, text in SupertonicProvider.voices], self.swedish_voice()
        return self.voices(), self.current_voice()

    def set_reading_voice(self, name: str) -> None:
        """Pick a voice from the player: a Swedish one while Swedish is read, else the engine's."""
        if self.reading_language() == languages.SWEDISH:
            self.set_swedish_voice(name)
        else:
            self.set_voice(name)

    def swedish_voices(self) -> list[tuple[str, str]]:
        """(voice id, menu label) pairs for reading Swedish; empty while Swedish is not added."""
        if languages.SWEDISH not in languages.added(self.cfg):
            return []
        return list(SupertonicProvider.voices)

    def swedish_voice(self) -> str:
        """The voice Swedish text is read with (F1 unless the user picked another)."""
        return SupertonicProvider(self.cfg.get(SupertonicProvider.section(), {})).voice

    def set_swedish_voice(self, name: str) -> None:
        """Persist the Swedish voice. A Swedish reading in progress restarts at the current
        sentence with the new voice, staying paused if it was paused."""
        if name not in dict(SupertonicProvider.voices):
            raise ValueError(f"unknown voice {name}")
        if name == self.swedish_voice():
            return
        self.cfg = config.update(**{f"{SupertonicProvider.section()}.voice": name})
        log.info("Swedish voice set to %s", name)
        if self.reader.is_active() and self.reader.status.provider.startswith(SupertonicProvider.label):
            self.reader.restart_from_current()

    def provider_configured(self, name: str) -> bool:
        """Set up to read, without waiting for the Keychain (a key not read yet counts as there)."""
        return get_provider(name, self.cfg).configured(wait=False) is not False

    def add_api_key(self, name: str, key: str) -> str:
        """Prove a key works with one real synthesis, then save it and switch to that engine.
        Returns "" on success, else a short message for the user. Blocks for as long as the
        request takes (the engine's own timeout, no retries): call it off the main thread."""
        cls = REGISTRY[name]
        if not allowed(name, self.cfg):
            return policy.refusal(cls.label)
        key = key.strip()
        if not key:
            return "Paste your API key first."
        if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in key):
            return "That doesn't look like an API key. Keys have no spaces or line breaks, so copy it again."
        section = cls.section()
        try:
            cls(self.cfg.get(section, {}), api_key=key).synthesize("Hello from Lyssna.")
        except Exception as e:
            log.warning("new %s key rejected: %s", name, error_summary(e))
            return f"That key didn't work. {e}"
        where = host.KEY_STORE if config.save_api_key(section, key) else "the config file"
        log.info("saved a new %s API key in %s", section, where)
        self.set_provider(name)
        return ""

    def _dictation_engine(self, name: str):
        """(cls, set_engine, allowed, refusal) for a speech or cleanup engine by name."""
        if name in transcribers.REGISTRY:
            return transcribers.REGISTRY[name], self.set_transcriber, transcribers.allowed, transcribers.refusal
        if name in cleaners.REGISTRY:
            return cleaners.REGISTRY[name], self.set_cleaner, cleaners.allowed, cleaners.refusal
        raise ValueError(f"unknown dictation engine {name}")

    def dictation_key_state(self, name: str) -> bool | None:
        """Does this dictation engine have its key? None while the Keychain has not answered."""
        cls = self._dictation_engine(name)[0]
        return cls(self.cfg.get(cls.section(), {})).configured(wait=False)

    def add_dictation_key(self, name: str, key: str) -> str:
        """The dictation counterpart of add_api_key: prove the key works with one request that
        costs nothing, save it where voice keys go, and use that engine for dictation (as the
        speech engine or the cleanup). The voice provider is left as it is. Returns "" on
        success, else a short message for the user. Blocks for the request: call it off the
        main thread."""
        cls, use, is_allowed, refusal = self._dictation_engine(name)
        if not is_allowed(name, self.cfg):
            return refusal(cls.label)
        key = key.strip()
        if not key:
            return "Paste your API key first."
        if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in key):
            return "That doesn't look like an API key. Keys have no spaces or line breaks, so copy it again."
        section = cls.section()
        error = cls(self.cfg.get(section, {}), api_key=key).check_key()
        if error:
            log.warning("new %s key for dictation rejected (%d chars of detail, not logged)", section, len(error))
            return error
        where = host.KEY_STORE if config.save_api_key(section, key) else "the config file"
        log.info("saved a new %s API key in %s", section, where)
        use(name)
        return ""

    def local_dictation_models(self) -> list:
        """The model files dictation on this Mac uses that can run in this install: the speech
        model for the configured language, and the cleanup model where it runs (unless cleanup
        is off)."""
        found = []
        if transcribers.REGISTRY[transcribers.LOCAL].can_run():
            found.append(transcribers.get_transcriber(transcribers.LOCAL, self.cfg).model())
        if cleaners.cleanup_on(self.cfg) and cleaners.REGISTRY[cleaners.LOCAL].can_run():
            found.append(dictation_models.S1_MINI)
        return found

    def use_local_dictation(self) -> None:
        """Dictate with the engines on this Mac; picking each starts its model's download if
        it is missing. Cleanup stays off when it was turned off."""
        self.set_transcriber(transcribers.LOCAL)
        if cleaners.cleanup_on(self.cfg) and cleaners.REGISTRY[cleaners.LOCAL].can_run():
            self.set_cleaner(cleaners.LOCAL)

    def microphone_status(self) -> str:
        """"granted", "denied" or "undetermined"."""
        return self.dictation.mic_status()

    def request_microphone(self) -> None:
        """Ask macOS for microphone access (it shows its prompt only the first time)."""
        self.dictation.request_mic(self._mic_answered)

    def has_stored_key(self, name: str) -> bool:
        """Is there a key for this engine in the Keychain or the config file (the places the
        app can remove it from; a key in the environment is out of its reach)? Never waits for
        the Keychain: False until it has been read."""
        section = REGISTRY[name].section()
        return bool(config.file_api_key(section) or keystore.has_key(section))

    def remove_api_key(self, name: str) -> None:
        """Forget the saved key for this engine (and any engine sharing its config section).
        If the current engine used it, move to the free voice on this Mac."""
        section = REGISTRY[name].section()
        keystore.delete(section)
        if config.file_api_key(section):
            self.cfg = config.update(**{f"{section}.api_key": ""})
        log.info("removed the %s API key", section)
        current = REGISTRY.get(self.cfg.get("provider"))
        if current is not None and current.needs_key and current.section() == section:
            self.set_provider(local_fallback())

    def set_selection_button(self, enabled: bool) -> None:
        """Show or hide the play button that pops up after selecting text. Persisted."""
        self.selection_button_enabled = enabled
        self.cfg = config.update(**{"ui.selection_button": enabled})
        log.info("selection play button %s", "on" if enabled else "off")
        self.notify("Play button on" if enabled else "Play button off", ttl=1.5)

    def toggle_selection_button(self) -> None:
        self.set_selection_button(not self.selection_button_enabled)

    def set_auto_hide(self, enabled: bool) -> None:
        """Keep the idle pill out of sight until the cursor comes near its spot. Persisted;
        the app applies it to the pill."""
        self.auto_hide_enabled = enabled
        self.cfg = config.update(**{"ui.auto_hide": enabled})
        log.info("idle pill auto-hide %s", "on" if enabled else "off")

    def set_wave(self, enabled: bool) -> None:
        """Let the resting wave ripple now and then. Persisted; the app applies it to the pill."""
        self.wave_enabled = enabled
        self.cfg = config.update(**{"ui.wave": enabled})
        log.info("idle pill wave %s", "on" if enabled else "off")

    def theme(self) -> str:
        """The theme the config asks for (ui.layout.tokens.THEMES), an unknown one read as orange."""
        return resolve_theme(self.cfg.get("ui", {}).get("theme"))

    def set_theme(self, name: str) -> str:
        """Choose the theme (Theme in the menu). Persisted; returns the theme to draw, which the
        app applies to the interface at once."""
        self.cfg = config.update(**{"ui.theme": resolve_theme(name)})
        log.info("theme %s", self.theme())
        return self.theme()

    def player_layout(self) -> dict:
        """Where the mini player was last left: dock ("left"/"right"/"bottom"/"") and position
        fractions (docked, y is the position along that edge)."""
        ui = self.cfg.get("ui", {})
        return {"dock": str(ui.get("player_dock", "")), "x": float(ui.get("player_x", -1)), "y": float(ui.get("player_y", -1))}

    def save_player_layout(self, dock: str, x: float, y: float) -> None:
        self.cfg = config.update(**{"ui.player_dock": dock, "ui.player_x": round(x, 4), "ui.player_y": round(y, 4)})

    def dictation_layout(self) -> dict:
        """Where the idle pill was last left while the player was not docked: edge ("left",
        "right", "bottom", or "" for the default bottom centre) and the position along it."""
        ui = self.cfg.get("ui", {})
        return {"dock": str(ui.get("dictation_dock", "")), "y": float(ui.get("dictation_y", -1))}

    def save_dictation_layout(self, dock: str, y: float) -> None:
        self.cfg = config.update(**{"ui.dictation_dock": dock, "ui.dictation_y": round(y, 4)})

    def history_section(self) -> str:
        """The section of the History window shown last: "dictations", "meetings" or "dictionary"."""
        return resolve_section(self.cfg.get("ui", {}).get("history_section"))

    def save_history_section(self, name: str) -> None:
        name = resolve_section(name)
        if name != self.history_section():
            self.cfg = config.update(**{"ui.history_section": name})

    def usage_summary(self) -> str:
        return usage.summary({n: c.price_per_million for n, c in REGISTRY.items()})

    # -- actions -----------------------------------------------------------------

    def speak_text(self, text: str) -> bool:
        if self._busy_dictating():
            return False
        return self.reader.speak(text)

    def speak_selection(self) -> None:
        """Grab whatever is selected in the front app and read it. Runs async: capture can take ~0.5s."""
        if self._busy_dictating():
            return

        def run():
            own = self.own_selection() if self.own_selection is not None else None
            if own is None:
                text, source = capture.selection_or_clipboard()
            elif own.strip():
                text, source = own, "selection (Lyssna's window)"
            else:  # our window, nothing selected: never a copy sent to our own window
                text, source = capture.clipboard_text(), "clipboard"
            if not text.strip():
                self.notify("Nothing selected")
                return
            log.info("speaking %d chars from %s", len(text), source)
            self.reader.speak(text)

        threading.Thread(target=run, daemon=True, name="lyssna-capture").start()

    def speak_clipboard(self) -> None:
        if self._busy_dictating():
            return
        text = capture.clipboard_text()
        if not text.strip():
            self.notify("Clipboard is empty")
            return
        self.reader.speak(text)

    def toggle_pause(self) -> None:
        if self.dictating() and self.reader.status.state == "paused":
            self._busy_dictating()  # resuming now would read into the microphone
            return
        self.reader.toggle_pause()

    def stop(self) -> None:
        self.reader.stop()

    def next(self) -> None:
        self.reader.next()

    def prev(self) -> None:
        self.reader.prev()

    def seek_to(self, fraction: float) -> None:
        """Scrub to a fraction (0..1) of the whole reading."""
        self.reader.seek_to(fraction)

    def set_speed(self, speed: float) -> float:
        speed = self.reader.set_speed(speed)
        self.cfg = config.update(speed=speed)
        return speed

    def faster(self) -> None:
        self.set_speed(self.reader.speed + SPEED_STEP)

    def slower(self) -> None:
        self.set_speed(self.reader.speed - SPEED_STEP)

    def shutdown(self) -> None:
        # First, so nothing below can keep it from happening: a meeting recording is closed and
        # kept, and its transcript is made at the next launch.
        self.meeting.shutdown()
        self.stop_call_watch()
        self.reader.stop()
        kokoro.DOWNLOAD.cancel()  # the partial file stays; the next attempt resumes it
        kokoro.UPGRADE.cancel()
        self.dictation.cancel(quiet=True)
        self.recorder.cancel()  # the session cancels on its worker; this releases the microphone now
        if self.dictation.watcher is not None:
            self.dictation.watcher.stop()
        for download in list(dictation_models.DOWNLOADS.values()):
            download.cancel()
        from .dictation.cleaners import s1mini

        s1mini.unload()
        self.dictation.close()  # after the cancel queued above, so the microphone is released first

    # -- languages -------------------------------------------------------------------

    def language_state(self, code: str) -> LanguageState:
        """Where the language stands, across all its downloads (speech model, helper, voice)."""
        if code not in languages.OPTIONAL or code not in languages.added(self.cfg):
            return LanguageState("absent")
        ms = languages.models(code)
        downloads = [m.download() for m in ms]
        total = sum(m.total_bytes for m in ms)
        if any(d.active() for d in downloads):
            done = sum(m.total_bytes if m.present() else (d.done_bytes if d.active() else 0)
                       for m, d in zip(ms, downloads, strict=True))
            return LanguageState("downloading", min(1.0, done / total) if total else 0.0)
        if all(m.present() for m in ms):
            return LanguageState("ready", 1.0)
        errors = [d.error for m, d in zip(ms, downloads, strict=True) if d.error and not m.present()]
        return LanguageState("error", 0.0, errors[0] if errors else LANGUAGE_FAILED)

    def language_add(self, code: str) -> None:
        """Add a language: write it into [languages] added and start its downloads. The
        observers hear about the progress and the end, as for the other model downloads."""
        if code not in languages.OPTIONAL:
            raise ValueError(f"unknown language {code}")
        self.reload_config()
        codes = languages.added(self.cfg)
        if code not in codes:
            self.cfg = config.update(**{"languages.added": [*codes, code]})
        log.info("language %s added", code)
        self._download_language(code)

    def language_remove(self, code: str) -> None:
        """Stop using a language and free its space: take it out of the config, stop a reading
        in its voice, unload its models, then delete its model files (ModelSet.delete_files),
        except any that English or another added language still needs. Adding it again
        downloads it again."""
        self.reload_config()
        codes = languages.added(self.cfg)
        if code in codes:
            self.cfg = config.update(**{"languages.added": [c for c in codes if c != code]})
            log.info("language %s removed", code)
        if code == languages.SWEDISH and self.reader.is_active() \
                and self.reader.status.provider.startswith(SupertonicProvider.label):
            self.reader.stop()
        self._unload_language(code)
        keep = {m.name for other in languages.added(self.cfg) for m in languages.models(other)}
        keep |= {m.name for m in [*self.local_dictation_models(), *(self.meeting_models() or [])]}
        gone = [m for m in languages.models(code) if m.name not in keep]
        for model in gone:  # a running download holds its .part open (Windows cannot delete it) and
            download = model.download()  # would put the finished file in place afterwards
            if download.active():
                download.cancel()
                download.wait()
        for model in gone:
            model.delete_files()  # the .part files too; a file it cannot delete is logged
        self._language_changed(code)

    @staticmethod
    def _unload_language(code: str) -> None:
        """Drop the language's models from memory before their files go."""
        if code != languages.SWEDISH:
            return
        from .dictation.transcribers import whisper
        from .providers import supertonic

        whisper.unload()
        with supertonic._load_lock:
            supertonic._engine = None

    def _language_changed(self, code: str) -> None:
        for fn in list(self.language_observers):
            try:
                fn(code)
            except Exception:
                log.exception("language observer failed")

    def _download_language(self, code: str) -> None:
        for m in languages.models(code):
            if not m.present():
                m.download().start(on_done=lambda _err, c=code: self._language_changed(c))
        self._language_changed(code)
        with self._language_lock:
            if code in self._language_watching:
                return
            self._language_watching.add(code)
        threading.Thread(target=self._watch_language, args=(code,), daemon=True,
                         name=f"lyssna-language-{code}").start()

    def _watch_language(self, code: str, poll: float = 1.0) -> None:
        """Tell the observers about the progress once a second while the language downloads."""
        try:
            while any(m.download().active() for m in languages.models(code)):
                self._language_changed(code)
                time.sleep(poll)
        finally:
            with self._language_lock:
                self._language_watching.discard(code)
        self._language_changed(code)

    def _resume_languages(self) -> None:
        """At launch: an added language whose downloads did not finish carries on quietly."""
        try:
            for code in languages.added(self.cfg):
                if not languages.ready(code):
                    self._download_language(code)
        except Exception:
            log.exception("could not resume the language downloads")

    def _offer_language(self, code: str, text: str) -> bool:
        """Offer a language once ever: the toast, and its code in [languages] offered."""
        with self._language_lock:
            self.reload_config()
            if code in languages.added(self.cfg) or code in languages.offered(self.cfg):
                return False
            self.cfg = config.update(**{"languages.offered": [*languages.offered(self.cfg), code]})
        log.info("offering language %s", code)
        self.toast(Notice(text, ADD_SWEDISH, lambda: self.open_languages(), seconds=12.0, key=LANGUAGE_OFFER_KEY))
        return True

    def offer_language_for_text(self, text: str) -> bool:
        """Reading aloud: Swedish text while Swedish is not added offers it, once ever. True
        when the offer was shown."""
        if languages.SWEDISH in languages.added(self.cfg) or languages.SWEDISH in languages.offered(self.cfg):
            return False
        if languages.text_language(text, (languages.ENGLISH, languages.SWEDISH)) != languages.SWEDISH:
            return False
        return self._offer_language(languages.SWEDISH, LANGUAGE_OFFER_TEXT)

    def _notice_language(self, result: DictationResult) -> None:
        """Without Swedish added: when 2 of the last 3 dictations sounded Swedish (judged from
        what the English model wrote, at no cost), offer Swedish once."""
        cfg = self.cfg
        if languages.SWEDISH in languages.added(cfg) or languages.SWEDISH in languages.offered(cfg):
            return
        if result.transcriber != transcribers.LOCAL or not result.raw.strip():
            return
        try:
            from .dictation.vocabulary import shared

            known = {t.lower() for t in shared().terms()}
        except Exception:
            known = set()
        flagged = languages.sounds_swedish(result.raw, known)
        with self._language_lock:
            self._heard_swedish = [*self._heard_swedish, flagged][-LANGUAGE_SEEN:]
            offer = sum(self._heard_swedish) >= LANGUAGE_FLAGGED
            if offer:
                self._heard_swedish = []
        if offer:
            self._offer_language(languages.SWEDISH, LANGUAGE_OFFER_HEARD)

    # -- dictation -------------------------------------------------------------------

    def _make_dictation(self, pipeline=None, recorder=None, inserter=None, watcher=None, **options) -> DictationSession:
        """The dictation session with the real pipeline, microphone, paste and correction
        watcher; tests pass fakes for any of them (and the session's own options)."""
        if pipeline is None:
            from .dictation.pipeline import DictationPipeline

            pipeline = DictationPipeline(self._dictation_config)
        if recorder is None:
            from .dictation.recorder import Recorder

            recorder = Recorder()
        if inserter is None:
            from .dictation.insert import Inserter

            inserter = Inserter()
        if watcher is None:
            from .dictation.learn import EditWatcher

            watcher = EditWatcher(self._learned)
        self.recorder = recorder
        session = DictationSession(
            pipeline, recorder, inserter, watcher=watcher, auto_learn=self._auto_learn,
            before_start=self._pause_reading, on_result=self._record_result, on_failed=self._record_failure,
            **options,
        )
        session.subscribe(self._dictation_changed)
        return session

    def _dictation_config(self) -> dict:
        """The config for one dictation, read fresh, with local-only mode applied."""
        self.reload_config()
        self._keep_dictation_local()
        return self.cfg

    def _auto_learn(self) -> bool:
        return bool(self.cfg.get("dictation", {}).get("auto_learn", True))

    @property
    def dictation_status(self) -> DictationStatus:
        return self.dictation.status

    def dictating(self) -> bool:
        """A dictation is recording or being turned into text."""
        return self.dictation.state in DICTATING

    def subscribe_dictation(self, fn: Callable[[DictationStatus], None]) -> None:
        self.dictation.subscribe(fn)

    def subscribe_toast(self, fn: Callable[[Notice], None]) -> None:
        self._toast_observers.append(fn)

    def toast(self, notice: Notice) -> None:
        for fn in list(self._toast_observers):
            try:
                fn(notice)
            except Exception:
                log.exception("toast observer failed")

    def dictation_start(self, hands_free: bool = False) -> bool:
        """Start recording; hands-free keeps recording until dictation_stop(). False when it
        cannot start now: busy, no microphone access yet, or the speech model still has to
        download (each says so in a toast). Called inline from the keyboard tap: stays quick."""
        if self.dictating() or not self._ready_to_record():
            return False
        if not self.dictation.start():
            return False
        if hands_free:
            self.dictation.lock()
            if self.push_to_talk is not None:
                self.push_to_talk.enter_locked()  # so the dictation key finishes it and Escape cancels it
        self._globe_hint_once()
        return True

    def dictation_lock(self) -> None:
        self.dictation.lock()

    def dictation_stop(self) -> None:
        self.dictation.stop()

    def dictation_cancel(self, quiet: bool = False) -> None:
        """Drop the recording; unless quiet, the toast offers Undo for a few seconds."""
        self.dictation.cancel(quiet=quiet)

    def dictation_undo(self) -> bool:
        """Bring back the recording that was just cancelled and turn it into text after all."""
        return self.dictation.undo_cancel()

    def warm_dictation(self) -> None:
        """At launch: get the microphone ready in the background, once access is granted."""
        threading.Thread(target=self.recorder.warm, daemon=True, name="lyssna-mic-warm").start()

    def warm_swedish_voice(self, delay: float = 5.0) -> bool:
        """At launch, with Swedish added and downloaded: load the Swedish voice in the background
        a few seconds later, so the first Swedish reading starts as fast as the next ones. True
        when the load was scheduled."""
        if languages.SWEDISH not in languages.added(self.cfg) or not languages.ready(languages.SWEDISH):
            return False
        timer = threading.Timer(delay, supertonic.warm)
        timer.daemon = True
        timer.name = "lyssna-swedish-voice-warm"
        timer.start()
        return True

    def _busy_dictating(self) -> bool:
        if not self.dictating():
            return False
        self.toast(Notice(BUSY, seconds=2.0))
        return True

    def _pause_reading(self) -> None:
        """The session's before_start: a reading in progress pauses and stays paused."""
        if self.reader.status.state in ("playing", "loading"):
            log.info("pausing the reading for a dictation")
            self.reader.toggle_pause()

    def _ready_to_record(self) -> bool:
        """First use: microphone access, then the speech model. Each missing piece is asked
        for (or downloaded) and explained in a toast; recording waits until all is there."""
        mic = self.dictation.mic_status()
        if mic == "undetermined":
            self.dictation.request_mic(self._mic_answered)
            self.toast(Notice(ASK_MIC))
            return False
        if mic != "granted":
            self.toast(Notice(NO_MIC, OPEN_SETTINGS, lambda: open_url(MIC_SETTINGS_URL), seconds=8.0))
            return False
        cfg = self.cfg
        name = transcribers.effective_transcriber(cfg, wait=False)  # on the key tap: never wait for the Keychain
        if not name:
            self.toast(Notice(NO_ENGINE))
            return False
        needed = []  # models the speech engine cannot run without
        engine = transcribers.get_transcriber(name, cfg)
        if not engine.sends_audio_off_device and hasattr(engine, "model") and not engine.model().present():
            needed.append(engine.model())
        extra = []  # the cleanup model: dictation works without it (rules only), so it does not block
        if cleaners.effective_cleaner(cfg, wait=False) == cleaners.LOCAL and not dictation_models.S1_MINI.present():
            extra.append(dictation_models.S1_MINI)
        if needed:
            self._get_models(needed, extra)
            return False
        for model in extra:
            model.download().start()
        return True

    def _mic_answered(self, granted: bool) -> None:
        log.info("microphone access %s", "granted" if granted else "refused")
        if granted:
            self.warm_dictation()

    def _get_models(self, needed: list, extra: list) -> None:
        """Download what dictation needs, with progress in a toast (and in the menu, which
        reads dictation_download_progress), then say when to try again."""
        for model in (*needed, *extra):
            model.download().start()
        self.toast(Notice(MODEL_PROGRESS.format(pct=int((self.dictation_download_progress() or 0.0) * 100)),
                          seconds=3.0, key="models"))
        with self._dictation_lock:
            if self._watching_models:
                return
            self._watching_models = True
        threading.Thread(target=self._watch_models, args=(needed,), daemon=True, name="lyssna-model-progress").start()

    def _watch_models(self, needed: list, poll: float = 1.0) -> None:
        try:
            while (progress := self.dictation_download_progress()) is not None:
                self.toast(Notice(MODEL_PROGRESS.format(pct=int(progress * 100)), seconds=3.0, key="models"))
                time.sleep(poll)
        finally:
            with self._dictation_lock:
                self._watching_models = False
        if all(model.present() for model in needed):
            self.toast(Notice(MODEL_READY, key="models"))
            return
        errors = [model.download().error for model in needed if model.download().error]
        self.toast(Notice(errors[0] if errors else MODEL_FAILED, key="models", seconds=8.0))

    def _globe_hint_once(self) -> None:
        """With Fn as the dictation key, macOS must not also react to the Globe key. Checked
        off the tap's thread; the hint shows once ever."""
        if not host.HAS_GLOBE_KEY or self._globe_checked or str(self.cfg.get("dictation", {}).get("hotkey", "fn")) != "fn":
            return
        self._globe_checked = True
        marker = config.STATE_DIR / GLOBE_MARKER
        if marker.exists():
            return

        def check() -> None:
            action = host.globe.globe_key_action()
            if action in ("nothing", "unknown"):
                return
            try:
                marker.write_text("")
            except OSError:
                log.warning("could not remember that the Globe key hint was shown")
            self.toast(Notice(GLOBE_HINT, OPEN_SETTINGS, lambda: open_url(KEYBOARD_SETTINGS_URL), seconds=8.0))

        threading.Thread(target=check, daemon=True, name="lyssna-globe-check").start()

    def _dictation_changed(self, st: DictationStatus) -> None:
        """Keep the push-to-talk key in step with the session, and turn its notices into toasts."""
        ptt = self.push_to_talk
        if ptt is not None and st.state not in _RECORDING and self.dictation.state not in _RECORDING:
            ptt.reset()  # ended by the pill, the time cap or an error: Escape must not be swallowed now
        with self._dictation_lock:
            seen = (st.state, st.message)
            if seen == self._last_dictation:
                return
            self._last_dictation = seen
        if st.state != "notice" or not st.message:
            return
        if st.can_undo:
            self.toast(Notice(st.message, "Undo", self.dictation_undo, seconds=self.dictation.undo_seconds))
        elif st.can_retry and self._retry_target is not None:
            entry_id, paste = self._retry_target
            self.toast(Notice(st.message, RETRY, lambda: self.retry_dictation(entry_id, paste=paste),
                              seconds=RETRY_SECONDS))
        else:
            self.toast(Notice(st.message))

    def _record_result(self, result: DictationResult) -> None:
        """Keep the dictation in the history, when this build has one."""
        if result.text.strip():
            with self._dictation_lock:
                self._last = ("text", result.text)
        try:
            self._notice_language(result)
        except Exception:
            log.exception("could not check the dictation's language")
        try:
            from .dictation import history
        except ImportError:
            return
        history.shared().add(result)

    # -- retry and Paste Last Dictation ------------------------------------------------

    def _record_failure(self, samples, message: str) -> None:
        """The session's on_failed: transcription failed. Save a failed history entry with its
        recording, or with history off (or the save failing) hold the samples in memory for
        the toast's few seconds. The toast's Retry then runs it again and pastes."""
        from .dictation import history
        from .dictation.failed import SAMPLE_RATE

        try:
            entry = history.shared().add_failed(samples, len(samples) / SAMPLE_RATE, self.current_transcriber())
        except Exception:
            log.exception("the failed dictation could not be saved; keeping it in memory")
            entry = None
        if entry is not None:
            entry_id = entry.id
        else:
            entry_id = MEMORY_PREFIX + uuid.uuid4().hex[:12]
            deadline = time.monotonic() + RETRY_SECONDS
            with self._dictation_lock:
                self._held = (entry_id, samples, deadline)
            timer = threading.Timer(RETRY_SECONDS + 0.5, self._forget_held, args=(entry_id,))
            timer.daemon = True
            timer.start()
        with self._dictation_lock:
            self._retry_target = (entry_id, True)
            self._last = ("failed", entry_id)

    def _forget_held(self, entry_id: str) -> None:
        """The in-memory recording's time is up: let go of the audio."""
        with self._dictation_lock:
            if self._held is not None and self._held[0] == entry_id:
                self._held = None

    def _failed_samples(self, entry_id: str):
        """The kept recording of a failed dictation, from memory or from disk; None when gone."""
        if entry_id.startswith(MEMORY_PREFIX):
            with self._dictation_lock:
                held = self._held
            if held is None or held[0] != entry_id or time.monotonic() > held[2]:
                return None
            return held[1]
        from .dictation import history

        store = history.shared()
        entry = next((e for e in store.entries() if e.id == entry_id), None)
        if entry is None or not entry.failed:
            return None
        samples = store.recordings.load(entry_id)
        if samples is None:
            store.delete(entry_id)  # a failed row whose recording is gone can never be retried
        return samples

    def retry_dictation(self, entry_id: str, paste: bool = True, on_done: Callable[[bool], None] | None = None) -> bool:
        """Run a failed dictation's kept recording again, with the engines chosen now. The
        failure toast's Retry pastes the text like a dictation (paste=True); History fills the
        row in place without pasting (paste=False). Each retry is one paid request with an
        online engine, so nothing here retries on its own. on_done(worked) is called when it
        finishes, on the session's thread. False when it could not start (dictating, or the
        recording is gone; a toast says which)."""
        if self.dictating():
            self.toast(Notice(RETRY_BUSY, seconds=2.0))
            return False
        samples = self._failed_samples(entry_id)
        if samples is None:
            log.info("retry: the recording is no longer available")
            self.toast(Notice(RECORDING_GONE))
            return False
        with self._dictation_lock:
            self._retry_target = (entry_id, paste)

        def worked(result: DictationResult) -> None:
            self._retried(entry_id, result)
            if on_done is not None:
                on_done(True)

        def failed(message: str) -> None:
            if on_done is not None:
                on_done(False)

        if not self.dictation.retry(samples, paste=paste, on_result=worked, on_failed=failed):
            self.toast(Notice(RETRY_BUSY, seconds=2.0))
            return False
        log.info("retrying a failed dictation (%s)", "paste" if paste else "history only")
        return True

    def _retried(self, entry_id: str, result: DictationResult) -> None:
        """A retry worked: the failed entry becomes a normal one (counted now), its recording goes."""
        with self._dictation_lock:
            if self._held is not None and self._held[0] == entry_id:
                self._held = None
            if self._retry_target is not None and self._retry_target[0] == entry_id:
                self._retry_target = None
            if result.text.strip():
                self._last = ("text", result.text)
        if not entry_id.startswith(MEMORY_PREFIX):
            from .dictation import history

            history.shared().complete(entry_id, result)

    def _latest(self) -> tuple[str, str] | None:
        """The most recent dictation: ("text", text) or ("failed", entry id); None when there is
        none. From the history when it is on, else from what this run kept in memory."""
        try:
            from .dictation import history
        except ImportError:
            history = None
        if history is not None:
            store = history.shared()
            if store.days() != 0:
                entries = store.entries()
                if entries:
                    latest = entries[0]
                    return ("failed", latest.id) if latest.failed else ("text", latest.text)
        with self._dictation_lock:
            return self._last

    def paste_last(self) -> None:
        """Paste Last Dictation: paste the most recent dictation again through the normal paste
        path; if it failed, retry it and paste the result. Runs off the caller's thread (the
        keyboard tap must stay quick)."""
        threading.Thread(target=self._paste_last, daemon=True, name="lyssna-paste-last").start()

    def _paste_last(self) -> None:
        latest = self._latest()
        if latest is None:
            self.toast(Notice(NOTHING_TO_PASTE, seconds=2.0))
            return
        kind, value = latest
        if kind == "failed":
            self.retry_dictation(value, paste=True)
            return
        if self.dictating():
            self._busy_dictating()
            return
        if not self.dictation.paste_text(value):
            self.toast(Notice(NOTHING_TO_PASTE, seconds=2.0))

    def _learned(self, observed: str, corrected: str) -> None:
        """A correction the user made to pasted text. A new term is announced with Undo."""
        from .dictation.vocabulary import shared

        vocabulary = shared()
        known = {term.casefold() for term in vocabulary.terms()}
        term = vocabulary.learn(observed, corrected)
        if term and term.casefold() not in known:
            self.toast(Notice(f"Learned: {term}", "Undo", lambda: vocabulary.remove(term)))

    # -- meetings ----------------------------------------------------------------------

    def _make_meeting(self, store=None, capture_factory=None, processor=None, **options) -> MeetingSession:
        """The meeting session with the shared meetings store, the real microphone and computer
        sound, and the transcript made with the configured speech model; tests pass fakes for any
        of them (and the session's own options)."""
        if store is None:
            from .meeting import store as meeting_store

            store = meeting_store.shared()
        session = MeetingSession(store, capture_factory or self._meeting_capture, processor or self._meeting_processor,
                                 keep_audio=self._keep_meeting_audio, **options)
        session.subscribe(self._meeting_changed)
        return session

    def _meeting_section(self) -> dict:
        section = self.cfg.get("meeting", {})
        return section if isinstance(section, dict) else {}

    def _keep_meeting_audio(self) -> bool:
        return bool(self._meeting_section().get("keep_audio", False))

    def _meeting_limits(self) -> tuple[float, float]:
        """(silence seconds, longest seconds) from [meeting]; a value that is not a number falls
        back to the default, and silence_minutes = 0 means never."""
        defaults = config.DEFAULTS["meeting"]
        section = self._meeting_section()

        def number(key: str) -> float:
            try:
                return float(section.get(key, defaults[key]))
            except (TypeError, ValueError):
                return float(defaults[key])

        minutes, hours = number("silence_minutes"), number("max_hours")
        silence = minutes * 60.0 if minutes > 0 else float("inf")
        longest = hours * 3600.0 if hours > 0 else float(defaults["max_hours"]) * 3600.0
        return silence, longest

    def _meeting_capture(self, folder, on_lost=None, on_silence=None, on_limit=None):
        """The meeting's two tracks: the microphone (a reader of its own, next to dictation's)
        and, where this computer can record it, the computer's sound."""
        from .meeting.capture import MeetingCapture

        microphone = host.require("mic").EngineInput()
        sysaudio = host.sysaudio
        computer_sound = sysaudio.EngineInput() if sysaudio is not None and sysaudio.AVAILABLE else None
        silence, longest = self._meeting_limits()
        return MeetingCapture(folder, microphone, computer_sound, on_lost=on_lost, on_silence=on_silence,
                              on_limit=on_limit, silence_seconds=silence, max_seconds=longest)

    def _meeting_processor(self, folder, progress, cancel) -> list[dict]:
        """The transcript, with the Parakeet version dictation's language asks for, and piece by
        piece in the added languages (lyssna.dictation.route) when there are any."""
        from .dictation import route
        from .meeting import process

        among = route.listening_for(self.cfg, transcribers.get_transcriber(transcribers.LOCAL, self.cfg))
        extra = {"among": among} if among else {}  # without a language added: the call as before
        return process.process(folder, model=self._meeting_speech_model(), progress=progress, cancel=cancel, **extra)

    def _meeting_speech_model(self):
        """The speech model a meeting's transcript uses: dictation's Parakeet for its language."""
        return transcribers.get_transcriber(transcribers.LOCAL, self.cfg).model()

    def meeting_models(self) -> list | None:
        """Every model a meeting's transcript needs (the speech model and the two speaker
        models), or None when meetings cannot run in this install."""
        if not transcribers.REGISTRY[transcribers.LOCAL].can_run():
            return None
        return [self._meeting_speech_model(), dictation_models.SPEAKER_SEGMENTATION, dictation_models.SPEAKER_EMBEDDING]

    @property
    def meeting_status(self) -> MeetingStatus:
        return self.meeting.status

    def subscribe_meeting(self, fn: Callable[[MeetingStatus], None]) -> None:
        """fn(MeetingStatus) on every change, on whatever thread made it."""
        self.meeting.subscribe(fn)

    def meeting_start(self, title: str = "") -> bool:
        """Start recording a meeting. First use asks for the microphone and downloads the
        models (each said in a toast); the first meeting ever shows the consent reminder
        (on_meeting_consent), which starts it. True when the recording started now. Called
        inline from the keyboard tap: stays quick."""
        state = self.meeting.state
        if state == "recording":
            return False
        if state == "processing":
            self.toast(Notice(MEETING_BUSY, seconds=3.0))
            return False
        if not self._ready_to_meet():
            return False
        if not self._meeting_consent_seen() and self.on_meeting_consent is not None:
            self.on_meeting_consent(lambda: self._begin_meeting(title, first=True))
            return False
        return self._begin_meeting(title)

    def _begin_meeting(self, title: str = "", first: bool = False) -> bool:
        """Start the recording. The first time (the reminder was just shown) it is remembered;
        later the toast says to tell the others."""
        if first:
            self._mark_meeting_consent_seen()
        if not self.meeting.start(title):
            return False
        log.info("meeting recording started")
        if not first:
            self.toast(Notice(MEETING_TOLD, COPY_MESSAGE, self.copy_chat_message, seconds=6.0, key=MEETING_KEY))
        return True

    def meeting_stop(self) -> bool:
        """Finish recording; the transcript is made next. False when nothing records."""
        return self.meeting.stop()

    def meeting_toggle(self) -> None:
        """The meeting hotkey and the menu row: stop the meeting recording, else start one."""
        if self.meeting.state == "recording":
            self.meeting_stop()
        else:
            self.meeting_start()

    def meeting_cancel(self) -> bool:
        """While recording: drop the meeting and its audio. While its transcript is made: stop
        that, keeping the audio."""
        return self.meeting.cancel()

    def resume_meetings(self) -> None:
        """At launch: make the transcripts of meetings the last run left unfinished, on a thread
        (reading the store waits on the disk)."""
        threading.Thread(target=self.meeting.resume_unfinished, daemon=True, name="lyssna-meeting-resume").start()

    def copy_chat_message(self) -> None:
        """Put the sentence for the call's chat on the clipboard (the app's copy_text)."""
        if self.copy_text is None:
            return
        try:
            self.copy_text(MEETING_CHAT_MESSAGE)
        except Exception:
            log.exception("copying the chat message failed")
            return
        self.toast(Notice(MESSAGE_COPIED, seconds=3.0, key=MEETING_KEY))

    def computer_sound_status(self) -> str:
        """"granted", "denied", "undetermined" (best effort, see host.sysaudio) or
        "unavailable" where this computer cannot record its sound."""
        sysaudio = host.sysaudio
        if sysaudio is None:
            return "unavailable"
        try:
            return sysaudio.status()
        except Exception:
            log.debug("the computer sound permission could not be read", exc_info=True)
            return "unavailable"

    def request_computer_sound(self) -> None:
        """Make the system ask for recording the computer's sound (it asks only the first time)."""
        sysaudio = host.sysaudio
        if sysaudio is not None:
            sysaudio.request(lambda granted: log.info("computer sound access %s", "granted" if granted else "not granted yet"))

    def _meeting_consent_seen(self) -> bool:
        return (config.STATE_DIR / MEETING_CONSENT_MARKER).exists()

    def _mark_meeting_consent_seen(self) -> None:
        try:
            (config.STATE_DIR / MEETING_CONSENT_MARKER).write_text("")
        except OSError:
            log.warning("could not remember that the meeting reminder was shown")

    def _ready_to_meet(self) -> bool:
        """First use: microphone access, then the models a transcript needs. Each missing piece
        is asked for (or downloaded) and explained in a toast; the meeting waits until all is there."""
        mic = self.dictation.mic_status()
        if mic == "undetermined":
            self.dictation.request_mic(self._mic_answered)
            self.toast(Notice(MEETING_ASK_MIC))
            return False
        if mic != "granted":
            self.toast(Notice(NO_MIC, OPEN_SETTINGS, lambda: open_url(MIC_SETTINGS_URL), seconds=8.0))
            return False
        needed = self.meeting_models()
        if needed is None:
            self.toast(Notice(MEETING_NO_ENGINE))
            return False
        missing = [model for model in needed if not model.present()]
        if missing:
            self._get_meeting_models(missing)
            return False
        return True

    @staticmethod
    def _models_progress(models: list) -> float | None:
        """Fraction (0..1) of these models downloaded while any of them downloads, else None."""
        active = [m.download() for m in models if m.download().active()]
        if not active:
            return None
        total = sum(d.total_bytes for d in active)
        return min(1.0, sum(d.done_bytes for d in active) / total) if total else 0.0

    def _get_meeting_models(self, missing: list) -> None:
        """Download what a meeting needs, with progress in a toast, then offer to start."""
        for model in missing:
            model.download().start()
        self.toast(Notice(MEETING_MODELS_PROGRESS.format(pct=int((self._models_progress(missing) or 0.0) * 100)),
                          seconds=3.0, key=MEETING_KEY))
        with self._meeting_lock:
            if self._watching_meeting_models:
                return
            self._watching_meeting_models = True
        threading.Thread(target=self._watch_meeting_models, args=(missing,), daemon=True,
                         name="lyssna-meeting-models").start()

    def _watch_meeting_models(self, missing: list, poll: float = 1.0) -> None:
        try:
            while (progress := self._models_progress(missing)) is not None:
                self.toast(Notice(MEETING_MODELS_PROGRESS.format(pct=int(progress * 100)), seconds=3.0, key=MEETING_KEY))
                time.sleep(poll)
        finally:
            with self._meeting_lock:
                self._watching_meeting_models = False
        if all(model.present() for model in missing):
            # Never started by itself: recording others must be the user's own act, at that moment.
            self.toast(Notice(MEETING_MODELS_READY, START_MEETING, self.meeting_start, seconds=10.0, key=MEETING_KEY))
            return
        errors = [model.download().error for model in missing if model.download().error]
        self.toast(Notice(errors[0] if errors else MEETING_MODELS_FAILED, key=MEETING_KEY, seconds=8.0))

    def _meeting_changed(self, st: MeetingStatus) -> None:
        """Say once, in a toast, why a recording stopped by itself, and that the computer's sound
        is not being heard (with the way to allow it)."""
        from .meeting.session import SOUND_LOST

        if not st.message or st.state not in ("recording", "processing"):
            return
        seen = (st.session, st.message)
        with self._meeting_lock:
            if seen in self._meeting_told:
                return
            self._meeting_told.add(seen)
        if st.message == SOUND_LOST:
            url = host.SYSAUDIO_SETTINGS_URL
            action = (OPEN_SETTINGS, lambda: open_url(url)) if url else ("", None)
            self.toast(Notice(st.message, action[0], action[1], seconds=10.0))
        else:
            self.toast(Notice(st.message, seconds=8.0))

    # -- calls -------------------------------------------------------------------------

    def _init_calls(self) -> None:
        """The call watch's state. It starts with start_call_watch(), which the app calls at launch."""
        self.detect_calls_enabled = bool(self._meeting_section().get("detect_calls", True))
        self._call_lock = threading.Lock()
        self._call_rules = CallRules()
        self._call_watcher = None
        self._call_session = 0  # the meeting session that recorded during a detected call; 0 for none

    def calls_available(self) -> bool:
        """This computer can tell which apps use the microphone (host.calls)."""
        calls = host.calls
        return calls is not None and bool(calls.AVAILABLE)

    def start_call_watch(self) -> None:
        """Watch for calls, where this computer can and [meeting] detect_calls is on."""
        if not (self.detect_calls_enabled and self.calls_available()):
            return
        with self._call_lock:
            if self._call_watcher is not None:
                return
            self._call_rules = CallRules()
            watcher = self._call_watcher = host.calls.Watcher(self._calls_polled, every_poll=True)
        watcher.start()

    def stop_call_watch(self) -> None:
        with self._call_lock:
            watcher, self._call_watcher = self._call_watcher, None
        if watcher is not None:
            watcher.stop()  # outside the lock: the watcher's last poll may be waiting for it

    def set_detect_calls(self, enabled: bool) -> None:
        """Offer to record calls, or stop watching for them. Persisted."""
        self.detect_calls_enabled = enabled
        self.cfg = config.update(**{"meeting.detect_calls": enabled})
        log.info("asking to record calls %s", "on" if enabled else "off")
        if enabled:
            self.start_call_watch()
        else:
            self.stop_call_watch()

    @property
    def hide_indicator_enabled(self) -> bool:
        """[meeting] hide_indicator: the meeting capsule tucks into the screen edge until the
        cursor comes near."""
        return bool(self._meeting_section().get("hide_indicator", config.DEFAULTS["meeting"]["hide_indicator"]))

    def set_hide_indicator(self, enabled: bool) -> None:
        """Hide Pill During Meetings in the menu. Persisted; the app applies it to the pill."""
        self.cfg = config.update(**{"meeting.hide_indicator": enabled})
        log.info("hiding the meeting capsule %s", "on" if enabled else "off")

    def _calls_polled(self, callers: list, now: float | None = None) -> None:
        """On the watcher's thread, after every poll: offer to record a call once, and stop a
        meeting that recorded during a call when that call ends. A meeting that never saw a
        call is never stopped here."""
        now = time.monotonic() if now is None else now
        st = self.meeting.status
        recording = st.state == "recording"
        allowed = self.detect_calls_enabled and st.state != "processing" and not self.dictating()
        with self._call_lock:
            event = self._call_rules.update(now, callers, allowed=allowed, recording=recording)
            if recording and self._call_rules.active:
                self._call_session = st.session
            ended = event is not None and event.kind == "ended"
            stop = ended and recording and self._call_session == st.session
            if ended:
                self._call_session = 0
        if event is None:
            return
        if event.kind == "offer":
            log.info("a call app is using the microphone: offering to record")
            self.toast(Notice(CALL_OFFER.format(app=event.app), RECORD, self.meeting_start, seconds=CALL_OFFER_SECONDS,
                              key=CALL_KEY))
        elif stop and self.meeting_stop():
            log.info("the call ended: meeting recording stopped")
            self.toast(Notice(CALL_ENDED, seconds=8.0, key=CALL_KEY))

    # -- CLI socket ----------------------------------------------------------------

    def dispatch(self, req: dict) -> dict:
        cmd = req.get("cmd")
        simple = {
            "selection": self.speak_selection, "clipboard": self.speak_clipboard, "pause": self.toggle_pause,
            "stop": self.stop, "next": self.next, "prev": self.prev, "status": lambda: None,
        }
        if cmd == "speak":
            ok = self.speak_text(req.get("text", ""))
            return {"ok": ok, "status": self.status_dict()}
        if cmd == "dictate":
            return self._dictate_cmd(str(req.get("value", "")).lower())
        if cmd == "meeting":
            return self._meeting_cmd(str(req.get("value", "status")).lower())
        if cmd == "speed":
            self.set_speed(float(req.get("value", 1.0)))
        elif cmd == "seek":
            self.reader.seek(float(req.get("value", 10.0)))
        elif cmd == "seek_to":
            self.seek_to(float(req.get("value", 0.0)))
        elif cmd == "voice":
            try:
                self.set_voice(str(req.get("value", "")))
            except ValueError as e:
                return {"ok": False, "error": str(e)}
        elif cmd == "button":
            value = str(req.get("value", "toggle")).lower()
            self.set_selection_button(not self.selection_button_enabled if value == "toggle" else value in ("on", "true", "1"))
        elif cmd in simple:
            simple[cmd]()
        elif cmd in self.extensions:
            return self.extensions[cmd](req)
        else:
            return {"ok": False, "error": f"unknown command {cmd!r}"}
        return {"ok": True, "status": self.status_dict()}

    def _dictate_cmd(self, action: str) -> dict:
        """`dictate start` records hands-free (no key is held), `stop` finishes, `cancel` drops it."""
        if action == "start":
            ok = self.dictation_start(hands_free=True)
        elif action == "stop":
            ok = self.dictation.state in _RECORDING
            self.dictation_stop()
        elif action == "cancel":
            ok = self.dictation.state in _RECORDING
            self.dictation_cancel()
        else:
            return {"ok": False, "error": "use: dictate start | stop | cancel"}
        return {"ok": ok, "status": self.status_dict()}

    def _meeting_cmd(self, action: str) -> dict:
        """`meeting start` records (the first time the reminder window shows first), `stop`
        finishes and makes the transcript, `cancel` drops the recording, `status` only reports."""
        if action == "start":
            ok = self.meeting_start()
        elif action == "stop":
            ok = self.meeting_stop()
        elif action == "cancel":
            ok = self.meeting_cancel()
        elif action == "status":
            ok = True
        else:
            return {"ok": False, "error": "use: meeting start | stop | cancel | status"}
        return {"ok": ok, "status": self.status_dict()}
