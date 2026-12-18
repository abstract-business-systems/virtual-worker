"""Agent configuration from environment variables."""
import os


def _int(name, default):
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def _float(name, default):
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


CONFIG = {
    # identity / behavior
    "wake_name": os.environ.get("VW_NAME", "Alex"),
    # spoken once right after joining so people know the worker is ready;
    # {name} is the wake name. Set VW_GREETING="" to disable.
    "greeting": os.environ.get(
        "VW_GREETING",
        "Hi, I'm {name}, your virtual worker, and I'm ready. Just say my name."),
    "operator_name": os.environ.get("VW_OPERATOR_NAME", "Operator"),
    "browser_profile": os.environ.get("VW_BROWSER_PROFILE",
                                      os.path.expanduser("~/.browser-profile")),
    # sockets / data
    "socket_path": os.environ.get(
        "VW_SOCKET",
        next((c for c in ["/run/virtual-worker/agent.sock",
                          os.path.expanduser("~/vw-data/run/agent.sock"),
                          os.path.expanduser("~/run/agent.sock")] if os.path.exists(c)),
             os.path.expanduser("~/vw-data/run/agent.sock"))),
    "display": os.environ.get("DISPLAY", ":99"),
    # audio buses (created by ensure_pulse_setup)
    "sink": os.environ.get("VW_SINK", "vw_speaker"),        # meeting audio plays here
    "mic_source": os.environ.get("VW_MIC", "vw_mic"),        # what Chrome uses as mic
    "browser_path": os.environ.get("VW_BROWSER_PATH", ""),  # e.g. /usr/bin/chromium
    "tts_sink": os.environ.get("VW_TTS_SINK", "vw_tts"),     # TTS plays here -> vw_mic
    # loops
    "screen_interval": _float("VW_SCREEN_INTERVAL", 5.0),    # req 6: ~5s polling
    "screen_diff_threshold": _float("VW_SCREEN_DIFF", 0.02),
    # OCR of a 1080p frame costs ~10-25 CPU-seconds; a live call changes the
    # screen constantly, so cap how often it may run (it starves STT/TTS).
    "ocr_min_interval": _float("VW_OCR_MIN_INTERVAL", 30.0),
    "stt_sample_rate": _int("VW_STT_RATE", 16000),
    "stt_window_max": _float("VW_STT_WINDOW_MAX", 12.0),
    "stt_silence": _float("VW_STT_SILENCE", 0.5),
    "stt_model": os.environ.get("VW_STT_MODEL", "base.en"),
    # voice
    "tts_engine": os.environ.get("VW_TTS_ENGINE", "auto"),  # auto|openrouter|espeak
    "tts_model": os.environ.get("VW_TTS_MODEL", "openai/gpt-audio-mini"),
    "tts_voice": os.environ.get("VW_TTS_VOICE", "onyx"),
    "tts_sample_rate": _int("VW_TTS_RATE", 24000),
    # ElevenLabs (neural voice, same API shape the pi privateer-speak uses)
    "elevenlabs_api_key": os.environ.get("VW_ELEVENLABS_API_KEY", ""),
    "eleven_voice": os.environ.get("VW_ELEVEN_VOICE", "Adam"),
    "eleven_model": os.environ.get("VW_ELEVEN_MODEL", "eleven_flash_v2_5"),
    # meeting
    "google_email": os.environ.get("GOOGLE_EMAIL", ""),
    "google_password": os.environ.get("GOOGLE_PASSWORD", ""),
    "join_timeout": _int("VW_JOIN_TIMEOUT", 90),
    # timezone for reminders created in-meeting
    "default_tz": os.environ.get("VW_TZ", "UTC"),
    # demo
    "demo_mode": os.environ.get("VW_DEMO", "0") == "1",
    "action_display": os.environ.get("VW_ACTION_DISPLAY", ""),
    "xauthority": os.environ.get("VW_XAUTHORITY",
                                 os.path.expanduser("~/.Xauthority")),
}