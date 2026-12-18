"""Virtual worker agent: joins a meeting, listens, answers, remembers.

Threads:
  - AgentClient reader  : persistent backend link; dispatches pushes
                          (speak / reminder.due / meeting.join / ...)
  - audio loop          : parec -> endpointing -> STT -> transcript + wake flow
  - screen loop         : 5s screenshot diff -> OCR text -> transcript (req 6)

The PoC demo (vw demo) plays scripted utterances through the meeting bus with
espeak so the full STT -> wake -> brain -> TTS loop runs end-to-end without a
real Google account. The real flow uses the same path once joined via Meet.
"""
import os
import queue
import tempfile
import re
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor

from vw_common import send_msg, recv_msg

from . import actions as actions_mod
from . import audio as audio_mod
from . import browser as browser_mod
from . import parse as parse_mod
from . import screen as screen_mod
from . import speak as speak_mod
from . import stt as stt_mod
from .config import CONFIG


class AgentClient:
    """Persistent connection to the backend with push handling."""

    def __init__(self, socket_path, push_handler):
        self.socket_path = socket_path
        self.push_handler = push_handler
        self.sock = None
        self.buf = bytearray()
        self.send_lock = threading.Lock()
        self.pending = {}
        self.pending_lock = threading.Lock()
        self._counter = 0
        self._queue = queue.Queue()
        self._pool = ThreadPoolExecutor(max_workers=3,
                                        thread_name_prefix="push")
        self.connected = threading.Event()

    def start(self):
        threading.Thread(target=self._loop, daemon=True,
                         name="backend-link").start()
        threading.Thread(target=self._handler_loop, daemon=True,
                         name="push-handler").start()
        for _ in range(120):
            if self.connected.is_set():
                return True
            time.sleep(0.5)
        return False

    def _loop(self):
        buf = bytearray()
        while True:
            try:
                if self.sock is None:
                    import socket as _s
                    self.sock = _s.socket(_s.AF_UNIX, _s.SOCK_STREAM)
                    self.sock.connect(self.socket_path)
                    buf.clear()
                    send_msg(self.sock, {"type": "hello", "role": "agent"})
                    self.connected.set()
                    print("[agent] connected to backend", flush=True)
                msg = recv_msg(self.sock, buf)
                if msg is None:
                    raise ConnectionError("backend closed")
                if msg.get("type") == "result":
                    self._dispatch(msg)   # resolve inline, never queue results
                else:
                    self._queue.put(msg)  # pushes run on the handler thread
            except Exception:
                self.connected.clear()
                if self.sock:
                    try:
                        self.sock.close()
                    except OSError:
                        pass
                self.sock = None
                time.sleep(2)

    def _dispatch(self, msg):
        if msg.get("type") == "result":
            with self.pending_lock:
                entry = self.pending.pop(msg.get("req_id"), None)
            if entry:
                ev, box = entry
                box.update(msg)
                ev.set()

    def _handler_loop(self):
        """Push messages run on a small pool (NOT the reader thread) so slow
        handlers (TTS, selftest) never block other pushes or the link."""
        while True:
            msg = self._queue.get()
            self._pool.submit(self._safe_handle, msg)

    def _safe_handle(self, msg):
        try:
            self.push_handler(msg)
        except Exception:
            traceback.print_exc()

    def send_push(self, msg):
        """Send an arbitrary message to the backend (thread-safe)."""
        with self.send_lock:
            send_msg(self.sock, msg)

    def request(self, msg, timeout=120):
        req_id = "a%d" % (self._next_id(),)
        msg = dict(msg)
        msg["req_id"] = req_id
        ev = threading.Event()
        box = {}
        with self.pending_lock:
            self.pending[req_id] = (ev, box)
        with self.send_lock:
            send_msg(self.sock, msg)
        if not ev.wait(timeout):
            with self.pending_lock:
                self.pending.pop(req_id, None)
            raise TimeoutError("backend did not answer %s" % msg["type"])
        if not box.get("ok"):
            raise RuntimeError(box.get("error", "backend error"))
        return box.get("data", {})

    def _next_id(self):
        with self.pending_lock:
            self._counter += 1
            return self._counter


class Worker:
    def __init__(self):
        self.client = AgentClient(CONFIG["socket_path"], self.on_push)
        self.browser = browser_mod.Browser()
        # the worker carries its own brain: it looks at the screen and decides
        from vw_backend.brain import Brain
        self.brain = Brain()
        self.segmenter = None
        self.screen_watcher = None
        self.parec = None
        self._lock = threading.Lock()
        self.transcript_count = 0
        self.spoken = []            # every text the worker said aloud
        self.joined_url = None
        self.meeting_id = None
        self._last_wake_ts = 0.0
        self._mute_until = 0.0
        self._last_spoken = ""
        self._armed_until = 0.0
        self._cancel_token = 0   # bumped by stop commands; in-flight output is dropped
        self._latency_records = []
        self._latency_condition = threading.Condition()

    # ---- lifecycle -------------------------------------------------------------
    def start(self):
        buses = audio_mod.ensure_pulse_setup()
        print("[agent] audio buses: %s" % buses, flush=True)
        screen_mod.ensure_xvfb()
        if not self.client.start():
            raise RuntimeError("cannot reach backend at %s"
                               % CONFIG["socket_path"])
        self.segmenter = stt_mod.Segmenter()
        threading.Thread(target=self._audio_loop, daemon=True,
                         name="audio-loop").start()
        self.screen_watcher = screen_mod.ScreenWatcher(self._on_screen_change)
        threading.Thread(target=self.screen_watcher.run, daemon=True,
                         name="screen-loop").start()
        # warm the STT model so the first question does not stall
        threading.Thread(target=stt_mod.get_model, daemon=True).start()
        print("[agent] running (wake name: %r)" % CONFIG["wake_name"], flush=True)

    # ---- push handlers -----------------------------------------------------------
    def on_push(self, msg):
        t = msg.get("type")
        if t == "speak":
            self.say(msg["text"], once_key=msg.get("once_key"))
        elif t == "reminder.due":
            self.say("Reminder for %s: %s" % (msg["who"], msg["what"]),
                     once_key="reminder-%s" % msg["id"])
        elif t == "meeting.join":
            data = {}
            try:
                data = self.join_meeting(msg["url"])
            except Exception as exc:
                data = {"error": str(exc)}
            self.client.send_push({
                "type": "result", "req_id": msg.get("req_id"),
                "ok": "error" not in data, "data": data})
        elif t == "status":
            self.client.send_push({
                "type": "result", "req_id": msg.get("req_id"), "ok": True,
                "data": self.status()})
        elif t == "selftest":
            data = {}
            try:
                data = self.selftest()
            except Exception as exc:
                data = {"error": str(exc), "report": {}}
            self.client.send_push({
                "type": "result", "req_id": msg.get("req_id"),
                "ok": "error" not in data, "data": data})
        elif t == "action":
            name = msg.get("name")
            if name == "rejoin":
                url = msg.get("url") or self._active_meeting_url()
                if not url:
                    send = {"type": "result", "req_id": msg.get("req_id"),
                            "ok": False, "error": "no meeting url"}
                    self.client.send_push(send)
                    return
                def run():
                    try:
                        self._do_rejoin(url)
                        ok, data = True, {"rejoined": True}
                    except Exception as exc:
                        ok, data = False, {"error": str(exc)}
                    self.client.send_push({"type": "result",
                                           "req_id": msg.get("req_id"),
                                           "ok": ok, "data": data})
                threading.Thread(target=run, daemon=True).start()
            elif name == "leave":
                def run():
                    self._do_leave()
                    self.client.send_push({"type": "result",
                                           "req_id": msg.get("req_id"),
                                           "ok": True, "data": {"left": True}})
                threading.Thread(target=run, daemon=True).start()
            else:
                self.client.send_push({"type": "result",
                                       "req_id": msg.get("req_id"),
                                       "ok": False,
                                       "error": "unknown action %s" % name})
        elif t == "comp":
            # backend-driven computer control (brain 2.0 tool calls)
            def run():
                op = msg.get("op")
                data, ok, err = {}, True, None
                try:
                    if op == "screenshot":
                        import base64
                        path = actions_mod.screenshot()
                        from PIL import Image
                        raw = open(path, "rb").read()
                        with Image.open(path) as im:
                            w, h = im.size
                        data = {"image": base64.b64encode(raw).decode(),
                                "w": w, "h": h}
                    elif op == "locate":
                        hits = actions_mod.locate_all(str(msg.get("text", "")))
                        data = {"hits": [(int(x), int(y)) for x, y in hits][:8]}
                    elif op == "click":
                        actions_mod.click(int(msg["x"]), int(msg["y"]))
                    elif op == "double_click":
                        actions_mod.xdotool("mousemove", str(int(msg["x"])),
                                        str(int(msg["y"])),
                                        "click", "--repeat", "2", "--delay", "80", "1")
                    elif op == "type":
                        actions_mod.type_text(str(msg.get("text", "")))
                    elif op == "key":
                        actions_mod.key(str(msg.get("keys", "")))
                    elif op == "scroll":
                        amt = int(msg.get("amount", -3))
                        actions_mod.xdotool(
                            "click", "--repeat", str(max(1, abs(amt))),
                            "--delay", "60", "4" if amt > 0 else "5")
                    elif op == "open_url":
                        actions_mod.open_url(str(msg.get("url", "")))
                    else:
                        ok, err = False, "unknown op %r" % op
                except Exception as exc:
                    ok, err = False, str(exc)
                out = {"type": "result", "req_id": msg.get("req_id"),
                       "ok": ok, "data": data}
                if err:
                    out["error"] = err
                self.client.send_push(out)
            threading.Thread(target=run, daemon=True, name="comp").start()
        elif t == "demo":
            data = {}
            try:
                data = self.demo()
            except Exception as exc:
                traceback.print_exc()
                data = {"error": str(exc)}
            self.client.send_push({
                "type": "result", "req_id": msg.get("req_id"),
                "ok": "error" not in data, "data": data})
        elif t == "latency":
            data = {}
            try:
                data = self.latency_demo(int(msg.get("trials", 5)))
            except Exception as exc:
                traceback.print_exc()
                data = {"error": str(exc)}
            self.client.send_push({
                "type": "result", "req_id": msg.get("req_id"),
                "ok": "error" not in data, "data": data})

    # ---- meeting join (requirement 1): vision-driven ---------------------------
    def join_meeting(self, url):
        # register the meeting on the backend BEFORE joining, so transcript and
        # screen text captured while joining / in the lobby are not dropped.
        # Memory is tied to a team; always re-register (a previous demo meeting
        # must not own this one).
        try:
            team = CONFIG.get("team") or "Product"
            platform = "teams" if "teams.microsoft.com" in url else "meet"
            data = self.client.request({"type": "meeting.start",
                                        "platform": platform, "url": url,
                                        "team": team})
            self.meeting_id = data.get("meeting_id")
        except Exception as exc:
            print("[agent] meeting.start failed: %s" % exc, flush=True)
        if url.startswith("demo://"):
            # scripted demo meeting: no real browser navigation
            self.joined_url = url
        else:
            print("[agent] joining meeting: %s" % url, flush=True)
            try:
                result = self._vision_join(url)
            except Exception as exc:
                # no vision brain available -> fall back to scripted flow
                print("[agent] vision join unavailable (%s); scripted fallback"
                      % exc, flush=True)
                result = self.browser.join(url)
            self.joined_url = url
            # join unmuted: the worker speaks as a full participant (its mic
            # bus is silent unless TTS is playing, so no risk of echo)
            try:
                self.browser.set_mic(unmute=True)
            except Exception:
                pass
            self._greet_async()
        return {"joined": self.joined_url}

    _GREET_DELAY = 1.5   # let the mic unmute settle before speaking

    def _greet_async(self):
        """Introduce the worker in one short sentence right after joining, so
        people know it is ready. Runs in a thread: `vw join` returns at once."""
        text = (CONFIG.get("greeting") or "").format(name=CONFIG["wake_name"])
        if not text:
            return

        def run():
            time.sleep(self._GREET_DELAY)
            try:
                self.say(text, once_key="greet:%s" % (self.meeting_id,))
            except Exception as exc:
                print("[agent] greeting failed: %s" % exc, flush=True)
        threading.Thread(target=run, daemon=True, name="greet").start()

    def _vision_join(self, url, max_steps=18):
        """Look at the screen, decide, act, repeat - until in the meeting."""
        b = self.browser
        b.goto(url)
        actions = []
        for step in range(max_steps):
            time.sleep(2.5)                     # let the page settle
            png = b.shot_png()
            decision = self.brain.decide_action(
                png, b.page.url, b.page.title(), actions)
            action = decision.get("action", "wait")
            reason = decision.get("reason", "")
            print("[agent] vision step %d: %s - %s" % (step, action, reason),
                  flush=True)
            actions.append("%s: %s" % (action, reason)[:140])
            if action == "done":
                return {"joined": url, "via": "vision", "reason": reason}
            if action == "give_up":
                return {"error": "brain gave up: %s" % reason}
            if action in ("click", "fill", "key", "wait"):
                try:
                    b.act(decision)
                except Exception as exc:
                    print("[agent] act failed: %s" % exc, flush=True)
        return {"error": "join did not complete within %d vision steps" % max_steps}

    # ---- audio loop (requirements 2, 3) ----------------------------------------------
    def _audio_loop(self):
        buses = audio_mod.ensure_pulse_setup()
        proc = audio_mod.start_recording(buses["sink_monitor"],
                                         CONFIG["stt_sample_rate"])
        print("[agent] recording meeting audio from %s" % buses["sink_monitor"],
              flush=True)
        chunk = int(0.2 * CONFIG["stt_sample_rate"]) * 2  # 0.2s of s16le
        while True:
            pcm = proc.stdout.read(chunk)
            if not pcm:
                time.sleep(0.5)
                proc = audio_mod.start_recording(
                    buses["sink_monitor"], CONFIG["stt_sample_rate"])
                continue
            try:
                seg = self.segmenter.feed_pcm(pcm)
            except Exception:
                traceback.print_exc()
                continue
            if seg:
                text, dur = seg
                # Carry STT timestamps into the same trace as model and TTS.
                timing = dict(getattr(self.segmenter, "last_timing", None) or {})
                self._handle_segment(text, dur, timing)

    def _handle_segment(self, text, dur, timing=None):
        text = text.strip()
        timing = dict(timing or {})
        timing["recognized_at"] = time.monotonic()
        print("[agent] heard: %r (%.1fs)" % (text, dur), flush=True)
        self._append_transcript(speaker=CONFIG["operator_name"], text=text)
        low = text.lower()
        now = time.time()
        # STOP works even while Luna is speaking (the echo guard would
        # otherwise swallow the command exactly when it matters most).
        if self._is_stop_command(low, text):
            self.stop_speaking()
            return
        if now < self._mute_until:
            print("[agent] ignoring echo of own voice: %r" % text[:60],
                  flush=True)
            return
        if (self._contains_wake(low) or now < self._armed_until) and \
                self._run_intent(low, text):
            return
        if self._contains_wake(low):
            question = self._strip_wake(text).strip(" ,.?!")
            if sum(c.isalpha() for c in question) >= 3:
                self._handle_command(question, timing)
            else:
                # bare wake name: arm for the question that follows
                self._armed_until = now + 12
                self._last_wake_ts = now
                print("[agent] wake name alone - waiting for the question",
                      flush=True)
            return
        if now < self._armed_until and sum(c.isalpha() for c in text) >= 6:
            self._handle_command(text, timing)
            return
        if now - self._last_wake_ts < 30 and sum(c.isalpha() for c in text) >= 6 \
                and ("?" in text or low.startswith(self._FOLLOWUP_STARTS)):
            # a direct follow-up right after Alex answered
            self._handle_command(text, timing)
            return
        if "remind" in low and (self._contains_wake(low) or
                                now < self._armed_until or
                                now - self._last_wake_ts < 30):
            # reminders only from someone addressing Luna - never from other
            # people's side conversations
            self._maybe_reminder(text)

    _FOLLOWUP_STARTS = (
        "and", "also", "then", "so", "why", "what else", "who else",
        "how", "what", "when", "where", "which", "who",
        "can you", "could you", "please", "tell me", "do you", "did you",
        "repeat", "say again", "say that again", "one more")

    _ALPHA_RE = None

    _STOP_PHRASES = (
        "stop", "stop it", "stop now", "stop talking", "stop speaking",
        "stop please", "please stop", "be quiet", "quiet", "shut up",
        "silence", "silence please", "enough", "that's enough",
        "thats enough", "never mind", "cancel that", "cancel", "skip it",
        "hold on", "wait wait", "one sec", "hang on")

    def _is_stop_command(self, low, text):
        """True only for a short, unambiguous halt addressed to Luna
        ("Luna stop", "stop Luna", "Luna be quiet"). Long requests that
        merely contain a stop-like word are NOT stops."""
        if not self._contains_wake(low):
            return False
        core = self._strip_wake(text).lower().strip(" ,.!?.\"")
        return core in self._STOP_PHRASES

    def stop_speaking(self):
        """Interrupt: silence audio now, drop in-flight output, abort any
        running brain loop on the backend."""
        self._cancel_token += 1
        self._armed_until = 0.0
        try:
            speak_mod.stop_playback()
        except Exception:
            pass
        try:
            self.client.request({"type": "brain.cancel"}, timeout=10)
        except Exception:
            pass
        print("[agent] STOP - speech interrupted", flush=True)

    def _run_intent(self, low, text):
        """Detect meeting-control intents (leave/rejoin) and execute them as
        a normal user would. Only runs when Luna was addressed (wake/armed)."""
        import re as _re
        wants_leave = bool(
            _re.search(r"\b(drop|leave|hang up|exit|get out)\b", low)
            and _re.search(r"\b(meeting|call)\b|this meeting", low))
        wants_rejoin = bool(
            _re.search(r"\b(rejoin|come back)\b", low)
            or ("join" in low and "again" in low))
        if not wants_leave and not wants_rejoin:
            return False
        self._last_wake_ts = time.time()   # follow-ups after actions count too
        if wants_rejoin:
            url = self._active_meeting_url()
            if not url:
                self.say("I do not have a meeting link to rejoin yet.")
                return True
            self.say("Okay, rejoining the meeting now.")
            threading.Thread(target=self._do_rejoin, args=(url,),
                             daemon=True, name="intent-rejoin").start()
        elif wants_leave:
            self.say("Okay, I am leaving the meeting now.")
            threading.Thread(target=self._do_leave, daemon=True,
                             name="intent-leave").start()
        return True

    def _active_meeting_url(self):
        try:
            data = self.client.request({"type": "meeting.url"}, timeout=15)
            return data.get("url") or None
        except Exception:
            return None

    def _do_leave(self):
        try:
            with self._lock:
                actions_mod.leave_meeting()
            print("[agent] action: left the meeting", flush=True)
        except Exception as exc:
            print("[agent] leave failed: %s" % exc, flush=True)

    def _do_rejoin(self, url):
        try:
            with self._lock:
                actions_mod.rejoin_meeting(url, CONFIG["wake_name"])
            print("[agent] action: rejoined the meeting", flush=True)
            # no announcement: Luna speaks only when called upon
        except Exception as exc:
            print("[agent] rejoin failed: %s" % exc, flush=True)
            self.say("Sorry, I could not rejoin the meeting.")

    def _strip_wake(self, text):
        """Remove the wake name (and fuzzy variants) from the start/middle."""
        import re
        wake = CONFIG["wake_name"].lower()
        pat = re.compile(r"\b[\w'\-]{0,3}%s[\w'\-]{0,3}\b" % re.escape(wake),
                         re.I)
        return pat.sub("", text)

    def _contains_wake(self, low):
        """Exact substring or fuzzy token match, so STT mis-hearings of the
        wake name ("a lex", "alice", "awlex", "lx", ...) still trigger."""
        wake = CONFIG["wake_name"].lower()
        if wake in low:
            return True
        import difflib
        import string
        for word in low.split():
            word = word.strip(string.punctuation)
            if not word or abs(len(word) - len(wake)) > 2:
                continue
            if difflib.SequenceMatcher(None, word, wake).ratio() >= 0.65:
                return True
        return False

    def _append_transcript(self, speaker, text):
        try:
            self.client.request({"type": "transcript.append",
                                 "ts": time.time(), "speaker": speaker,
                                 "text": text}, timeout=30)
            self.transcript_count += 1
        except Exception as exc:
            print("[agent] transcript.append failed: %s" % exc, flush=True)

    _COMMAND_STARTS = (
        "open", "close", "click", "go to", "goto", "browse", "visit",
        "find", "search", "look up", "look for", "check", "write", "make",
        "create", "join", "leave", "drop", "remember", "note", "take a note",
        "show me", "type", "press", "play", "stop", "start", "set",
        "calculate", "convert", "translate", "download", "screenshot",
        "summarize", "summarise", "email", "send", "mute", "unmute",
        "turn", "scroll", "refresh", "reload", "navigate", "switch", "share",
        "pause", "resume", "launch", "run", "save", "copy", "paste",
        "enable", "disable", "read", "pull up", "bring up")

    # politeness prefixes that must not hide the verb ("please open ...")
    _POLITE_RE = re.compile(
        r"^(?:please|can you|could you|would you|will you|hey|hi|ok|okay)\b[\s,.]*")

    @classmethod
    def _is_action(cls, low):
        """True when the utterance is a computer/action command (after peeling
        politeness prefixes) and therefore needs the agentic brain."""
        low = low.strip().lstrip(",. ")
        while True:
            m = cls._POLITE_RE.match(low)
            if not m or not m.end():
                break
            low = low[m.end():]
        return low.startswith(cls._COMMAND_STARTS)

    _QUESTION_STARTS = (
        "what", "when", "who", "where", "why", "how", "did", "is", "are",
        "was", "were", "do you", "did we", "can you tell", "tell me",
        "which", "repeat", "say again", "say that again")

    def _handle_command(self, command, timing=None):
        """Everything the operator asks Luna. Questions take the fast
        streaming path; computer/actions go to the brain (with an ack)."""
        low = command.lower()
        if low.startswith(("repeat", "say again", "say that again",
                           "one more time")):
            if self._last_spoken:
                self.say("Sure. " + self._last_spoken)
                return
        if "remind" in low:
            parsed = parse_mod.parse_reminder(command,
                                              default_tz=CONFIG["default_tz"])
            if parsed:
                self._maybe_reminder(command)
                return
        if self._is_action(low):
            self._dispatch_to_brain(command)
            return
        # questions, greetings and chit-chat: the fast streaming answer path.
        # (Sending these to the agentic brain made the worker say "One moment"
        # and then ramble about not finishing a task that never existed.)
        self._armed_until = 0.0
        self._last_wake_ts = time.time()
        self._answer_question(command, timing)

    def _dispatch_to_brain(self, command):
        import random
        self._last_wake_ts = time.time()
        self._armed_until = 0.0
        ack = random.choice([
            "On it.", "Sure.", "One moment.", "Give me a second.",
            "Working on it.", "Okay."])
        try:
            self.say(ack)
        except Exception:
            pass
        tok = self._cancel_token

        def run():
            try:
                res = self.client.request({
                    "type": "brain.act", "text": command,
                    "requester": CONFIG["operator_name"],
                    "in_meeting": True}, timeout=300)
                say = (res.get("say") or "").strip()
                if say and tok == self._cancel_token:
                    self.say(say)
                elif say:
                    print("[agent] brain result dropped (stop pressed)",
                          flush=True)
            except Exception as exc:
                print("[agent] brain failed: %s" % exc, flush=True)
                if tok != self._cancel_token:
                    return
                try:
                    self._answer_question(command)
                except Exception:
                    try:
                        self.say("Sorry, I could not do that.")
                    except Exception:
                        pass
        threading.Thread(target=run, daemon=True,
                         name="brain-act").start()

    def _answer_question(self, question, timing=None):
        """Wake detected -> ask the brain -> speak the answer, sentence by
        sentence as they stream (first words within ~2s of generation)."""
        question = (question or "").strip()
        timing = dict(timing or {})
        timing["question_received_at"] = time.monotonic()
        print("[agent] asking brain: %r" % question, flush=True)
        try:
            timing["context_started_at"] = time.monotonic()
            context = self.client.request({
                "type": "context.get",
                "question": question,
                "requester": CONFIG["operator_name"],
                "meeting_id": self.meeting_id,
                "in_meeting": self.joined_url is not None,
            }, timeout=30)
            timing["context_finished_at"] = time.monotonic()
            context_timing = context.get("_timing") or {}
            timing["context_backend_ms"] = context_timing.get(
                "backend_context_ms")
        except Exception as exc:
            print("[agent] context.get failed: %s" % exc, flush=True)
            context = {}
        try:
            deltas = self.brain.stream_answer(
                question, context.get("transcript", []),
                context.get("kb_hits", []), context.get("segment_hits", []),
                context.get("summaries", []))
        except Exception as exc:
            print("[agent] streaming failed (%s), fallback" % exc, flush=True)
            try:
                data = self.client.request({
                    "type": "question",
                    "requester": CONFIG["operator_name"],
                    "text": question,
                    "meeting_id": self.meeting_id,
                    "in_meeting": self.joined_url is not None,
                    "recent_transcript": []}, timeout=120)
                answer = data.get("answer", "Sorry, I could not process that.")
            except Exception as exc2:
                answer = "Sorry, I could not process that. (%s)" % exc2
            self.say(answer)
            self._maybe_reminder(question)
            return
        self._speak_stream(deltas, question, timing)
        self._maybe_reminder(question)

    def _speak_stream(self, deltas, question, timing=None):
        """Consume streamed answer text; synthesize and play sentence by
        sentence, pipelined so playback of sentence k overlaps synthesis of
        sentence k+1."""
        import re
        synth_q = queue.Queue(maxsize=2)
        DONE = object()
        tok = self._cancel_token
        timing = dict(timing or {})

        def synth_worker():
            # The generator starts the network request only when iterated, so
            # model timing must begin immediately before this loop.
            buf = ""
            full = []
            first_sentence = True
            try:
                timing["model_started_at"] = time.monotonic()
                for delta in deltas:
                    if "model_first_delta_at" not in timing:
                        timing["model_first_delta_at"] = time.monotonic()
                    buf += delta
                    full.append(delta)
                    while True:
                        m = re.search(r"[.!?](?:\s|$)", buf)
                        if not m:
                            break
                        sentence = buf[:m.end()].strip()
                        buf = buf[m.end():]
                        if sentence and sum(c.isalpha() for c in sentence) >= 2:
                            wav = tempfile.NamedTemporaryFile(
                                suffix=".wav", delete=False)
                            wav.close()
                            try:
                                if first_sentence:
                                    timing["tts_started_at"] = time.monotonic()
                                speak_mod.tts_synth(sentence, wav.name)
                                if first_sentence:
                                    timing["tts_finished_at"] = time.monotonic()
                                    first_sentence = False
                                synth_q.put(wav.name)
                            except Exception as exc:
                                print("[agent] synth failed: %s" % exc,
                                      flush=True)
                if buf.strip():
                    wav = tempfile.NamedTemporaryFile(suffix=".wav",
                                                      delete=False)
                    wav.close()
                    try:
                        if first_sentence:
                            timing["tts_started_at"] = time.monotonic()
                        speak_mod.tts_synth(buf.strip(), wav.name)
                        if first_sentence:
                            timing["tts_finished_at"] = time.monotonic()
                            first_sentence = False
                        synth_q.put(wav.name)
                    except Exception as exc:
                        print("[agent] synth failed: %s" % exc, flush=True)
            finally:
                timing["model_finished_at"] = time.monotonic()
                synth_q.put(DONE)
                print("[agent] answer: %s" % "".join(full), flush=True)

        threading.Thread(target=synth_worker, daemon=True,
                         name="answer-synth").start()
        with self._lock:
            # NOTE: no per-utterance mute toggling — the worker joins unmuted
            # (join_meeting) and stays a full participant; set_mic from this
            # audio-loop thread trips Playwright's threading restriction.
            try:
                spoken_any = False
                while True:
                    item = synth_q.get()
                    if item is DONE:
                        break
                    if tok != self._cancel_token:
                        print("[agent] answer playback aborted (stop)",
                              flush=True)
                        break
                    try:
                        # First playback is the user-visible response-start
                        # boundary; later sentences only affect completion.
                        if "audio_started_at" not in timing:
                            timing["audio_started_at"] = time.monotonic()
                        speak_mod.play_wav_file(item)
                        spoken_any = True
                        self.spoken.append(open(item, "rb").read(1) and
                                          "")  # keep bookkeeping cheap
                    finally:
                        try:
                            os.unlink(item)
                        except OSError:
                            pass
                if not spoken_any:
                    speak_mod.tts_play("Sorry, I could not answer that.")
            finally:
                timing["response_finished_at"] = time.monotonic()
                self._report_latency(question, timing)

    def _report_latency(self, question, timing):
        """Emit a one-line trace for a real spoken question/answer cycle.

        Keep this as structured log output so a benchmark can be repeated
        without adding a database or changing the worker's runtime protocol.
        """
        import json

        def elapsed(start_name, end_name):
            start = timing.get(start_name)
            end = timing.get(end_name)
            if start is None or end is None:
                return None
            return round((end - start) * 1000, 3)

        context_ms = elapsed("context_started_at", "context_finished_at")
        backend_context_ms = timing.get("context_backend_ms")
        transport_ms = None
        if context_ms is not None and backend_context_ms is not None:
            transport_ms = round(context_ms - backend_context_ms, 3)
        fields = {
            # Audio and endpoint boundary.
            "speech_to_endpoint_ms": elapsed(
                "speech_started_at", "endpointed_at"),
            "endpoint_to_recognized_ms": elapsed(
                "endpointed_at", "recognized_at"),
            "speech_to_text_ms": elapsed(
                "speech_started_at", "stt_finished_at"),
            "stt_ms": elapsed("stt_started_at", "stt_finished_at"),
            # Agent-to-backend context boundary.
            "recognized_to_question_ms": elapsed(
                "recognized_at", "question_received_at"),
            "question_to_context_ms": elapsed(
                "question_received_at", "context_started_at"),
            "context_ms": context_ms,
            "context_backend_ms": backend_context_ms,
            "context_transport_ms": transport_ms,
            # Model and voice boundaries.
            "model_to_first_token_ms": elapsed(
                "model_started_at", "model_first_delta_at"),
            "first_tts_ms": elapsed("tts_started_at", "tts_finished_at"),
            "recognized_to_audio_ms": elapsed(
                "recognized_at", "audio_started_at"),
            "endpoint_to_audio_ms": elapsed(
                "endpointed_at", "audio_started_at"),
            "speech_to_audio_ms": elapsed(
                "speech_started_at", "audio_started_at"),
            "audio_playback_ms": elapsed(
                "audio_started_at", "response_finished_at"),
            "speech_to_finished_ms": elapsed(
                "speech_started_at", "response_finished_at"),
        }
        record = {"measurement_scope": "agent-local-pipeline",
                  "timing_version": 2, "question": question,
                  "metrics_ms": fields,
                  "speech_duration_s": timing.get("speech_duration_s")}
        with self._latency_condition:
            self._latency_records.append(record)
            self._latency_condition.notify_all()
        print("[latency] %s" % json.dumps(record, sort_keys=True), flush=True)

    def _maybe_reminder(self, text):
        rem = parse_mod.parse_reminder(text, default_tz=CONFIG["default_tz"])
        if not rem:
            return False
        rem["who"] = rem.get("who") or CONFIG["operator_name"]
        rem["dedup_key"] = "r:%d:%s" % (int(rem["due_utc"]),
                                        rem["what"][:60].lower())
        try:
            data = self.client.request({"type": "reminder.create", **rem},
                                       timeout=30)
        except Exception as exc:
            print("[agent] reminder.create failed: %s" % exc, flush=True)
            return False
        if data.get("created"):
            when = time.strftime("%H:%M:%S UTC", time.gmtime(rem["due_utc"]))
            self.say("Okay %s, I will remind you at %s." % (rem["who"], when))
            print("[agent] reminder created: %s" % data, flush=True)
            return True
        return False

    # ---- speaking (requirement 2) ------------------------------------------------
    def say(self, text, once_key=None):
        if not text:
            return
        if once_key:
            if once_key in self.spoken:
                return  # never repeat the same announcement (requirement 5)
            self.spoken.append(once_key)
        # do not listen to our own voice echoed back by the meeting
        self._mute_until = time.time() + 3.0 + 0.07 * len(text)
        with self._lock:
            print("[agent] speaking: %s" % text, flush=True)
            try:
                speak_mod.tts_play(text)
            except Exception as exc:
                print("[agent] tts failed: %s" % exc, flush=True)
            self.spoken.append(text)
            self._last_spoken = text

    # ---- screen loop (requirement 6) ------------------------------------------------
    def _on_screen_change(self, text):
        print("[agent] screen changed: %r" % text[:120], flush=True)
        self._append_transcript(speaker="screen", text=text)

    # ---- status / selftest / demo ------------------------------------------------------
    def status(self):
        return {
            "wake_name": CONFIG["wake_name"],
            "joined_url": self.joined_url,
            "meeting_id": self.meeting_id,
            "transcript_segments": self.transcript_count,
            "spoken_texts": len(self.spoken),
            "audio_loop": self.parec_alive() if self.parec else "lazy",
            "screen_loop": bool(self.screen_watcher and
                                not self.screen_watcher._stop.is_set()),
        }

    def parec_alive(self):
        return self.parec is not None and self.parec.poll() is None

    def selftest(self):
        report = {}
        def check(name, fn):
            try:
                report[name] = "PASS: %s" % (fn(),)
            except Exception as exc:
                report[name] = "FAIL: %s" % exc
        check("xvfb-screenshot", lambda: (screen_mod.ScreenWatcher()
              .screenshot().size[0] > 0) and "screenshot ok")
        check("pulse-buses", lambda: ", ".join(
            sorted(audio_mod.ensure_pulse_setup().values())))
        check("stt-model", lambda: stt_mod.get_model() is not None and
              "model loaded")
        check("tts-play", lambda: (speak_mod.tts_play("selftest") or None) is None
              and "played into %s" % CONFIG["tts_sink"])
        check("browser-render", self._check_browser)
        check("backend-roundtrip", lambda: self.client.request(
            {"type": "ping"}, timeout=30).get("pong") and "pong")
        check("acl-fail-closed", lambda: self.client.request(
            {"type": "kb.search", "requester": "nobody-%d" % time.time(),
             "query": "launch"}, timeout=30)["allowed"] is False and
            "unknown user gets nothing")
        check("reminder-scheduling", self._check_reminder_roundtrip)
        return {"report": report}

    def _check_browser(self):
        b = browser_mod.Browser()
        try:
            b._ensure()
            w = screen_mod.ScreenWatcher()
            before = w.ahash(w.screenshot())
            b.page.goto("data:text/html,<h1>virtual worker</h1>")
            time.sleep(1)
            after = w.ahash(w.screenshot())
            if before == after:
                raise AssertionError("screen did not change")
            return "chromium renders on %s" % CONFIG["display"]
        finally:
            b.close()

    def _check_reminder_roundtrip(self):
        got = threading.Event()
        box = {}
        orig = self.on_push

        def spy(msg):
            if msg.get("type") == "reminder.due":
                box.update(msg)
                got.set()
            else:
                orig(msg)
        self.on_push = spy
        self.client.push_handler = spy
        try:
            data = self.client.request({
                "type": "reminder.create", "who": "selftest", "what": "ping",
                "due_utc": time.time() + 2, "requester_tz": "UTC",
                "dedup_key": "selftest-%f" % time.time()}, timeout=15)
            if not data.get("created"):
                raise AssertionError("reminder not created: %s" % data)
            if not got.wait(20):
                raise AssertionError("reminder.due push never arrived")
            return "scheduler fired reminder #%s" % box.get("id")
        finally:
            self.on_push = orig
            self.client.push_handler = orig

    def latency_demo(self, trials=5):
        """Run question-only latency trials through the real audio pipeline."""
        trials = max(1, min(10, int(trials)))
        if self.meeting_id is None:
            self.join_meeting("demo://latency-meeting")
        self._append_transcript(
            speaker="system",
            text="latency benchmark context: launch is on October 20 and Bob "
                 "will prepare the report.")
        questions = [
            "%s, what did we agree about the launch?" % CONFIG["wake_name"],
            "%s, who will prepare the report?" % CONFIG["wake_name"],
            "%s, when is the launch?" % CONFIG["wake_name"],
            "%s, what is the main decision?" % CONFIG["wake_name"],
            "%s, what is the launch plan?" % CONFIG["wake_name"],
        ][:trials]
        with self._latency_condition:
            start_index = len(self._latency_records)
        records = []
        for question in questions:
            with self._latency_condition:
                before = len(self._latency_records)
            self._play_participant(question)
            deadline = time.monotonic() + 60
            with self._latency_condition:
                while len(self._latency_records) <= before:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    self._latency_condition.wait(remaining)
                if len(self._latency_records) > before:
                    records.append(self._latency_records[before])
            time.sleep(1)
        if not records:
            return {"trials": 0, "records": [], "summary_ms": {}}
        import math
        metric_names = sorted(records[0]["metrics_ms"])
        summary = {}
        for name in metric_names:
            values = sorted(r["metrics_ms"][name] for r in records)
            p50 = values[(len(values) - 1) // 2]
            p95 = values[max(0, math.ceil(len(values) * 0.95) - 1)]
            summary[name] = {"p50": round(p50, 1), "p95": round(p95, 1),
                             "min": round(values[0], 1),
                             "max": round(values[-1], 1)}
        return {"trials": len(records), "records": records,
                "summary_ms": summary, "start_record": start_index}

    def demo(self):
        """End-to-end scripted meeting played through the real audio pipeline."""
        if self.meeting_id is None:
            self.join_meeting("demo://local-meeting")   # registers team+meeting
        self._append_transcript(speaker="system", text="demo meeting started")
        script = [
            ("participant", "We agreed to launch the product on the twentieth "
             "of October, and Bob will prepare the report."),
        ]
        for speaker, line in script:
            self._play_participant(line)
        time.sleep(3)
        # 1) wake + question -> brain -> spoken answer
        self._play_participant("%s, what did we agree about the launch?"
                              % CONFIG["wake_name"])
        time.sleep(15)
        # 2) reminder -> scheduler -> spoken announcement (20s)
        self._play_participant(
            ("%s, remind me in 20 seconds to prepare the report."
             % CONFIG["wake_name"]))
        deadline = time.time() + 45
        while time.time() < deadline:
            if any("Reminder for" in s for s in self.spoken):
                break
            time.sleep(1)
        return {
            "transcript_segments": self.transcript_count,
            "spoken": list(self.spoken),
            "reminder_fired": any("Reminder for" in s for s in self.spoken),
        }

    def _play_participant(self, line):
        """A 'participant' speaks through the meeting bus (real STT hears it)."""
        print("[demo] participant says: %s" % line, flush=True)
        self._append_transcript(speaker="participant", text=line)
        import subprocess, tempfile, os as _os
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
            wav = f.name
        try:
            subprocess.run(["espeak-ng", "-v", "en-us", "-s", "140", "-w", wav,
                            line], check=True, capture_output=True, timeout=60)
            subprocess.run(["paplay", "--device=%s" % CONFIG["sink"], wav],
                           check=True, capture_output=True, timeout=120)
        finally:
            _os.unlink(wav)


def main():
    worker = Worker()
    worker.start()
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()