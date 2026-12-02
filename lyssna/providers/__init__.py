from __future__ import annotations

import logging

from .. import host, policy
from . import supertonic
from .base import Audio, Provider, ProviderError
from .cartesia import CartesiaProvider
from .elevenlabs import ElevenLabsProvider
from .inworld import InworldFlashProvider, InworldProvider
from .kokoro import KokoroProvider
from .openai import OpenAIProvider
from .supertonic import SupertonicProvider

log = logging.getLogger("lyssna.providers")

_PROVIDERS: list[type[Provider]] = [
    InworldProvider,
    InworldFlashProvider,
    CartesiaProvider,
    ElevenLabsProvider,
    OpenAIProvider,
    KokoroProvider,
]
if host.SYSTEM_VOICE == "say":  # the built-in voice: `say` on the Mac
    from .macos import MacOSSayProvider

    _PROVIDERS.append(MacOSSayProvider)
elif host.SYSTEM_VOICE == "sapi":  # the built-in SAPI voices on Windows
    from .windows import WindowsVoiceProvider

    _PROVIDERS.append(WindowsVoiceProvider)

REGISTRY: dict[str, type[Provider]] = {p.name: p for p in _PROVIDERS}


def get_provider(name: str, config: dict) -> Provider:
    cls = REGISTRY.get(name)
    if cls is None:
        raise ProviderError(f"Unknown provider '{name}'. Choose one of: {', '.join(REGISTRY)}")
    return cls(config.get(cls.section(), {}))


def _usable(p: Provider, wait: bool = True) -> bool:
    """Can this engine read right now, or after a one-time setup it does by itself? Engines
    that need a key need the key; Kokoro only needs its packages (it downloads its voice).
    With wait=False a key the Keychain has not answered for yet counts as there."""
    return p.can_run() and (not p.needs_key or p.configured(wait) is not False)


def allowed(name: str, config: dict) -> bool:
    """False for an engine that sends text off this Mac while local-only mode is on."""
    cls = REGISTRY.get(name)
    return cls is not None and not (cls.sends_text_off_device and policy.local_only(config))


def local_fallback() -> str:
    """The engine to land on when the chosen one cannot be used: the free Kokoro voice on
    this computer. When Kokoro cannot run in this install, the voice built into the system:
    `say` on the Mac, SAPI on Windows; elsewhere Kokoro even then (there is no system voice)."""
    if KokoroProvider.can_run():
        return KokoroProvider.name
    if host.SYSTEM_VOICE in REGISTRY:
        return host.SYSTEM_VOICE
    return KokoroProvider.name


def effective_provider(config: dict, wait: bool = True) -> str:
    """The configured provider if it can run as set up and local-only mode allows it.
    Otherwise local_fallback(). wait=False never waits for the Keychain (for display only:
    an unknown key counts as there, so never act on that answer)."""
    name = config.get("provider", "")
    if name in REGISTRY and allowed(name, config) and _usable(get_provider(name, config), wait):
        return name
    return local_fallback()


def language_for_reading(text: str, config: dict) -> tuple[str, bool]:
    """Which voice reads this text, decided once per reading. Returns (language, offer):
    language is the code to read in with the language voice (Supertonic) when the text is in a
    language the user added and downloaded, "" to read with the chosen engine as before; offer
    is True when the text is in a language that could be added but is not. An online engine
    the user chose is left alone (those voices read other languages themselves), and so is
    everything when lyssna.languages is not there."""
    cls = REGISTRY.get(config.get("provider", ""))
    if cls is not None and cls.sends_text_off_device and allowed(cls.name, config):
        return "", False
    try:
        from .. import languages
    except ImportError:
        return "", False
    try:
        added = languages.added(config)
        if added:
            lang = languages.text_language(text, [languages.ENGLISH, *added])
            if lang in added:
                usable = (lang in supertonic.LANGUAGES and SupertonicProvider.can_run()
                          and languages.ready(lang) and supertonic.model().present())
                return (lang if usable else ""), False  # still downloading: today's voice meanwhile
        missing = [c for c in languages.OPTIONAL if c not in added]
        if missing and languages.text_language(text, [languages.ENGLISH, *missing]) in missing:
            return "", True
    except Exception:
        log.exception("could not tell the language of the text; reading with the chosen voice")
    return "", False


def reading_provider(text: str, config: dict) -> tuple[Provider, bool]:
    """(the engine to read this text with, whether to offer adding its language): the
    configured engine, or Supertonic in the text's language (see language_for_reading)."""
    lang, offer = language_for_reading(text, config)
    if lang:
        return SupertonicProvider(config.get(SupertonicProvider.section(), {}), lang=lang), offer
    return get_provider(config["provider"], config), offer


__all__ = ["REGISTRY", "Audio", "Provider", "ProviderError", "SupertonicProvider", "allowed", "effective_provider",
           "get_provider", "language_for_reading", "local_fallback", "reading_provider"]
