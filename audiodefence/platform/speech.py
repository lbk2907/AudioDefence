"""Screen reader output, all of it through Prism: NVDA first; otherwise another screen reader (JAWS,
ZoomText, System Access and the rest, and Narrator); otherwise SAPI 5.  Windows' OneCore voices speak too, when
Settings asks for them.  On the Mac: VoiceOver, otherwise the system voice (platform/macspeech.py), which take
NVDA's and SAPI 5's places here.

This replaces VoiceOver's reading of labels and UIAccessibilityPostNotification announcements, and the port
counts as a VoiceOver player whichever of them is speaking (Speech.screen_reader_running).
"""
from __future__ import annotations

import ctypes
import logging
import queue
import threading
import time
from ctypes import wintypes
from xml.sax.saxutils import escape

from .. import localization
from . import host

log = logging.getLogger('speech')

#: PORT ADDITION: Settings -> Miscellaneous -> Speech output.  Automatic takes the first of these that can
#: speak, in this order; any other choice speaks through that one only, and the game is silent while it
#: cannot.
OUTPUTS = (('auto', 'Automatic'), ('nvda', 'NVDA'), ('jaws', 'JAWS'), ('zdsr', 'ZDSR'), ('narrator', 'Narrator'),
           ('zoomtext', 'ZoomText'), ('systemaccess', 'System Access'), ('windoweyes', 'Window-Eyes'),
           ('pctalker', 'PC-Talker'), ('boypcreader', 'Boy PC Reader'), ('sensereader', 'Sense Reader'),
           ('sapi', 'SAPI 5'), ('onecore', 'Windows OneCore'))
if host.MAC:
    #: the Mac's: VoiceOver where Windows has NVDA, and the system voice under SAPI 5's key, 'sapi', since it
    #: does SAPI 5's job and takes the same settings (Settings -> Speech's voice, rate, pitch and volume)
    OUTPUTS = (('auto', 'Automatic'), ('voiceover', 'VoiceOver'), ('sapi', 'System voice'))
#: the screen reader the game speaks to directly
SCREEN_READER = 'voiceover' if host.MAC else 'nvda'
#: PORT ADDITION: the outputs that are voices the game speaks with itself, each with a voice, rate, rate boost, pitch
#: and volume of its own.  On the Mac only the system voice: 'onecore' is not among its OUTPUTS
OWN_VOICES = ('sapi', 'onecore')
#: the choices Prism speaks for, by Prism's own names for them
PRISM_NAMES = {'jaws': 'JAWS', 'narrator': 'UIA', 'zoomtext': 'ZoomText', 'systemaccess': 'SystemAccess',
               'windoweyes': 'WindowEyes', 'pctalker': 'PCTalker', 'zdsr': 'ZDSR', 'boypcreader': 'BoyPCReader',
               'sensereader': 'SenseReader'}


_context = None
_context_tried = False


def _prism():
    """Prism's one context, which NVDA and the other screen readers are all reached through, or None where
    Prism cannot be loaded (vendor/prism/prism.dll missing, refusing to load, or of a newer shape than
    platform/prismdll.py was written for).

    Made once, by the first of `_Nvda` and `_Readers` to ask - which is `Speech()`, made in `__main__` before
    the window opens and before the engine plays a sound.  Loading the library directly takes about 4 ms
    (measured, 2026-10-25), so when hardly matters any more; it was chosen while Prism still came through the
    prismatoid package, whose import held the interpreter for 130 ms, which the game, mixing its own sound in
    Python, would have played as a gap."""
    global _context, _context_tried
    if not _context_tried:
        _context_tried = True
        try:
            from .prismdll import Context
            _context = Context()
        except Exception as exc:                          # not there, will not load, or the wrong shape
            log.info('Prism not available (%s): SAPI 5 only', exc)
            _context = None
    return _context


class _Nvda:
    """NVDA, through Prism's own NVDA backend (user request, 2026-10-25).

    Prism has NVDA's controller client inside it, so the game no longer carries a copy of its own
    (vendor/nvda, gone): one library speaks to every screen reader, as in the maintainer's other programs.
    Nothing else about NVDA changed.  It is still tried before every other screen reader, and still asked
    before every line whether it is running - a tenth of a millisecond through Prism, measured - so NVDA
    closing mid-game hands the next line straight to the next output, as the client's testIfRunning did.

    The backend is made here, as `Speech()` is - which loads Prism before any sound plays (`_prism`) - and
    made again, at most once a second, while it cannot be: Prism may refuse to make it with NVDA not running,
    and a player who starts NVDA after the game is heard by it within a second.  One that fails while
    speaking is let go and made again the same way."""

    RETRY_EVERY = 1.0                                     # seconds between tries at making the backend

    def __init__(self):
        self.backend = None
        self.next_try = 0.0
        self._backend()

    def _backend(self):
        if self.backend is None and time.monotonic() >= self.next_try:
            self.next_try = time.monotonic() + self.RETRY_EVERY
            ctx = _prism()
            if ctx is not None:
                try:
                    self.backend = ctx.create(ctx.id_of('NVDA'))
                except Exception as exc:
                    log.debug('NVDA not reachable through Prism just now: %s', exc)
        return self.backend

    def _drop(self, why) -> None:
        log.info('speech: NVDA let go (%s)', why)
        self.backend = None
        self.next_try = 0.0                               # made again at the next line

    def running(self) -> bool:
        backend = self._backend()
        if backend is None:
            return False
        try:
            return bool(backend.features.is_supported_at_runtime)
        except Exception:
            return False

    def speak(self, text: str, interrupt: bool, braille=None) -> bool:
        """`braille` is what the display shows, when it is not the line itself; '' leaves the display alone
        (PORT ADDITION: ui/reading.py)."""
        if not self.running():
            return False
        try:
            self.backend.speak(text, interrupt)
        except Exception as exc:
            self._drop(exc)
            return False
        braille = text if braille is None else braille
        if braille:
            try:
                self.backend.braille(braille)
            except Exception as exc:                      # the line was spoken: not lost over the display
                log.debug('NVDA would not braille a line: %s', exc)
        return True

    def stop(self) -> None:
        if self.running():
            try:
                self.backend.stop()
            except Exception as exc:
                self._drop(exc)


class _ProcessEntry(ctypes.Structure):                  # PROCESSENTRY32W
    _fields_ = [('dwSize', wintypes.DWORD), ('cntUsage', wintypes.DWORD), ('th32ProcessID', wintypes.DWORD),
                ('th32DefaultHeapID', ctypes.c_size_t), ('th32ModuleID', wintypes.DWORD),
                ('cntThreads', wintypes.DWORD), ('th32ParentProcessID', wintypes.DWORD),
                ('pcPriClassBase', ctypes.c_long), ('dwFlags', wintypes.DWORD),
                ('szExeFile', ctypes.c_wchar * 260)]


def process_running(exe: str) -> bool:
    """Whether a program with this file name ('narrator.exe') is running, from Windows' process list.
    A few milliseconds; False wherever the list cannot be read."""
    try:
        k32 = ctypes.WinDLL('kernel32')
        k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_ProcessEntry)]
        k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_ProcessEntry)]
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        snap = k32.CreateToolhelp32Snapshot(2, 0)       # TH32CS_SNAPPROCESS
    except (OSError, AttributeError):
        return False
    if not snap or snap == wintypes.HANDLE(-1).value:    # INVALID_HANDLE_VALUE
        return False
    try:
        entry = _ProcessEntry()
        entry.dwSize = ctypes.sizeof(entry)
        exe = exe.lower()
        more = k32.Process32FirstW(snap, ctypes.byref(entry))
        while more:
            if entry.szExeFile.lower() == exe:
                return True
            more = k32.Process32NextW(snap, ctypes.byref(entry))
        return False
    finally:
        k32.CloseHandle(snap)


class _Readers:
    """PORT ADDITION: the screen readers other than NVDA, through Prism (vendor/prism/prism.dll).

    NVDA is `_Nvda` above, on the same Prism context, and is asked before every line whether it is running.
    The others are tried in Speech output's order (OUTPUTS), not Prism's own.  Prism also offers plain
    voices (OneCore, its own SAPI); those are left out, so with no screen reader running the voice is the
    same SAPI 5 one as before, with its own settings (_Sapi), and OneCore's come through the same door
    (_OneCore).  Narrator is reached through Prism's UI Automation notifications ('UIA'), which Prism ranks
    last and which report themselves ready whether Narrator is running or not - sent with nothing listening, a
    line would be lost - so the game asks Windows itself whether Narrator.exe is running, and uses them only then.  A screen reader started
    while the game runs is looked for every few seconds, and one that stops or fails is let go at once and
    SAPI 5 speaks the line instead."""

    NARRATOR = 'UIA'                                      # Prism's name for what Narrator reads
    PROBE_EVERY = 5.0                                     # seconds between looks, while none is speaking
    CHECK_EVERY = 1.0                                     # seconds between asking the one in use

    def __init__(self):
        self.ctx = None
        self.ids = []
        self.reader = None
        self.only = None                                  # the one screen reader chosen, or None for any
        self.next_probe = 0.0
        self.checked = 0.0
        self.ctx = _prism()
        if self.ctx is None:
            return
        try:
            present = {self.ctx.name_of(bid): bid
                       for bid in (self.ctx.id_of(i) for i in range(self.ctx.backends_count))}
            self.ids = [present[PRISM_NAMES[key]] for key, _name in OUTPUTS
                        if key in PRISM_NAMES and PRISM_NAMES[key] in present]
            log.info('Prism: %s', ', '.join(self.ctx.name_of(bid) for bid in self.ids))
        except Exception as exc:
            log.info('Prism would not list its screen readers (%s): NVDA and SAPI 5 only', exc)
            self.ctx = None
            self.ids = []

    @classmethod
    def _running(cls, backend) -> bool:
        if backend.name == cls.NARRATOR:
            return process_running('narrator.exe')
        try:
            return bool(backend.features.is_supported_at_runtime)
        except Exception:
            return False

    def _drop(self, why) -> None:
        log.info('speech: %s let go (%s)', self.reader.name, why)
        self.reader = None
        self.next_probe = 0.0                             # look for another at once

    def current(self, only=None):
        """The screen reader to speak through, or None - any of them, or only the one Prism calls `only`."""
        if self.ctx is None:
            return None
        if only != self.only:                             # Speech output changed: look again, for it
            self.only, self.reader, self.next_probe = only, None, 0.0
        now = time.monotonic()
        if self.reader is not None and now - self.checked >= self.CHECK_EVERY:
            self.checked = now
            if not self._running(self.reader):
                self._drop('no longer running')
        if self.reader is None and now >= self.next_probe:
            self.next_probe = now + self.PROBE_EVERY
            for bid in self.ids:
                name = self.ctx.name_of(bid)
                if only is not None and name != only:
                    continue
                if name == self.NARRATOR and not process_running('narrator.exe'):
                    continue                              # not even made, with Narrator off
                try:
                    backend = self.ctx.create(bid)
                except Exception:
                    continue
                if self._running(backend):
                    self.reader, self.checked = backend, now
                    log.info('speech: %s, through Prism', backend.name)
                    break
        return self.reader

    def speak(self, text: str, interrupt: bool, only=None, braille=None) -> bool:
        """`braille` as for _Nvda.speak: what the display shows instead, or '' for nothing."""
        reader = self.current(only)
        if reader is None:
            return False
        try:
            features = reader.features
            if braille is not None and features.supports_speak:
                reader.speak(text, interrupt)             # the line, and the display apart from it
                if braille and features.supports_braille:
                    reader.braille(braille)
            elif features.supports_output:                # speech, and braille where there is a display
                reader.output(text, interrupt)
            else:
                reader.speak(text, interrupt)
            return True
        except Exception as exc:
            self._drop(exc)
            return False

    def stop(self) -> None:
        if self.reader is not None:
            try:
                self.reader.stop()
            except Exception as exc:
                self._drop(exc)


#: PORT ADDITION: Settings -> Miscellaneous -> SAPI 5 voice, rate, rate boost, pitch and volume.  A voice or
#: rate or volume of None is Control Panel's (whatever a new SpVoice starts with); pitch 0 is the voice's own.
SAPI_DEFAULTS = {'voice': None, 'rate': None, 'boost': False, 'pitch': 0, 'volume': None}


class _SapiThread(threading.Thread):
    """PORT ADDITION: a thread of SAPI's own, so a line the game speaks never stops the game.

    Every SAPI call costs the thread that makes it: measured here, 10 ms to hand over a line, 26 to 30 ms
    when it cuts off the one before, and up to 50 ms to stop.  On the main thread that is a stutter in the
    arena every time a row is read out, so the calls are made here instead.

    The voice belongs to this thread (COM objects do), which is why the settings are sent as commands
    rather than set from outside.  `generation` is what makes stopping instant: it goes up whenever the
    game interrupts, and a line whose generation has passed is dropped rather than spoken - what is already
    playing is cut by the caller, in SpeechAudio, before this thread has even woken up.
    """

    def __init__(self, sapi):
        super().__init__(daemon=True, name='sapi')
        self.sapi = sapi
        self.queue: 'queue.Queue' = queue.Queue()
        self.voice = None
        self.low = None                                   # the same voice as ISpVoice, which takes a stream
        self.card = None                                  # the output Windows gave it, kept to go back to
        self.rendering = False                            # whether its output is a memory stream just now
        self.streaming = False                            # whether it writes into the game as it speaks
        self.sink = None                                  # the stream it writes into (speech_stream.py)
        self.line = 0                                     # the generation of the line being written now
        self.audio = None                                 # its output as ISpeechAudio, for stopping it
        self.ready = threading.Event()

    # --- what the game asks for -----------------------------------------------------------------------
    def say(self, body: str, flags: int, engine: bool, generation: int) -> None:
        self.queue.put(('speak', generation, body, flags, engine))

    def silence(self, generation: int) -> None:
        self.queue.put(('stop', generation))

    def configure(self, voice_id, rate: int, volume: int) -> None:
        self.queue.put(('configure', voice_id, rate, volume))

    # --- the thread -----------------------------------------------------------------------------------
    def run(self) -> None:
        try:
            import comtypes
            comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
        except Exception as exc:                          # already initialised, or a build without it
            log.debug('SAPI thread: %s', exc)
        try:
            import comtypes.client
            self.voice = comtypes.client.CreateObject('SAPI.SpVoice')
            self.client = comtypes.client
            self.voice.AddRef()                           # never closed, which can wait for ever (_BoostThread)
            self.card = self.voice.AudioOutputStream      # Windows' own output, to give back to it later
        except Exception as exc:
            log.info('SAPI not available on its own thread: %s', exc)
            self.ready.set()
            return
        self.ready.set()
        while True:
            command = self.queue.get()
            try:
                if command[0] == 'quit':
                    self._to_windows()                    # the card back before the stream is let go of
                    self.sink = None
                    return
                if command[0] == 'windows':               # the row was turned off just now
                    self._to_windows()
                    continue
                if command[0] == 'configure':
                    self._configure(*command[1:])
                elif command[0] == 'stop':
                    self._stop(command[1])
                elif command[0] == 'speak':
                    self._speak(*command[1:])
            except Exception:
                log.exception('SAPI thread: %s failed', command[0])

    def _configure(self, voice_id, rate: int, volume: int) -> None:
        token = self.sapi.token_on(self.voice, voice_id) if voice_id else None
        if token is None:
            # Control Panel's voice, as a new SpVoice starts on (OneCore's own default, for `_OneCore`).  Choosing it
            # after another voice used to leave this one on that other voice: nothing put it back (user report,
            # 2026-10-03), so the speech kept the last voice picked while the row said Control Panel.
            token = self.sapi.default_token(self.voice)
        if token.Id != self.voice.Voice.Id:
            self.voice.Voice = token
            if not self.rendering and not self.streaming:
                self._cut_what_is_playing()               # the voice before it, still speaking
                self._open_the_card()
        self.voice.Rate = rate
        self.voice.Volume = volume

    def _open_the_card(self) -> None:
        """Windows' output, in the quality of the voice that is on now.

        SAPI opens the card in the quality of the voice it is first asked with, Control Panel's, and keeps it: with
        a 16 kHz voice there every voice chosen in the game came out at 16 kHz, a 22 kHz one too, and starting the
        game again changed nothing (user report, 2026-12-28).  Handed over again, with leave to change its shape,
        it follows the voice."""
        self.voice.AllowAudioOutputFormatChangesOnNextSet = True
        self.voice.AudioOutputStream = self.card
        self.audio = None                                 # its ISpeechAudio is asked for again

    def _audio_stream(self):
        """The voice's own output, as the interface that can stop what is on its way to the card."""
        if self.audio is None:
            try:
                from comtypes.gen import SpeechLib
                self.audio = self.voice.AudioOutputStream.QueryInterface(SpeechLib.ISpeechAudio)
            except Exception as exc:
                log.debug('SAPI audio stream not reachable: %s', exc)
                self.audio = False
        return self.audio or None

    def _cut_what_is_playing(self) -> None:
        """Stop the voice now: drop what Windows already has of it, then purge, then let it run again."""
        audio = self._audio_stream()
        if audio is not None:
            audio.SetState(_Sapi.SAS_STOP)
        self.voice.Speak('', _Sapi.SVSF_ASYNC | _Sapi.SVSF_PURGE)
        if audio is not None:
            audio.SetState(_Sapi.SAS_RUN)

    def _stop(self, generation: int) -> None:
        if generation < self.sapi.generation:
            return
        self._cut_what_is_playing()

    #: how long a piece of a line may be before it is split again: the first short, so speech starts at
    #: once, and the rest longer, since they are made while the first is being heard.  Rendering a piece
    #: holds the interpreter for as long as it takes (SAPI hands its bytes over through COM), and the
    #: game's own sound is mixed by Python on the audio thread, so no piece may be a big one.
    FIRST_PIECE, LATER_PIECES = 45, 240

    @classmethod
    def pieces(cls, text: str) -> list:
        """The line in bits, split where a sentence ends, or a clause, or failing that a word."""
        import re
        parts = [p for p in re.split(r'(?<=[.!?:;])\s+', text.strip()) if p]
        out: list = []
        for part in parts:
            while len(part) > cls.LATER_PIECES:           # a sentence longer than a piece: cut at a comma
                cut = part.rfind(', ', 0, cls.LATER_PIECES)
                if cut < 40:
                    cut = part.rfind(' ', 0, cls.LATER_PIECES)
                if cut < 40:
                    cut = cls.LATER_PIECES
                out.append(part[:cut + 1].strip())
                part = part[cut + 1:].strip()
            if out and len(out[-1]) + len(part) + 1 <= (cls.FIRST_PIECE if len(out) == 1
                                                        else cls.LATER_PIECES):
                out[-1] = '%s %s' % (out[-1], part)       # short sentences go together
            else:
                out.append(part)
        return out or [text]

    def _speak(self, generation: int, body: str, flags: int, engine: bool) -> None:
        if generation < self.sapi.generation:             # interrupted before this one was reached
            return
        if engine and self._stream(generation, body, flags):
            return
        if engine and self._render(generation, body, flags):
            return
        self._to_windows()                                # the row was turned off: give the card back
        text, template = body
        whole = template % text if template else text
        if flags & _Sapi.SVSF_PURGE:                      # Windows plays it: cut what it is playing first
            audio = self._audio_stream()
            if audio is not None:
                audio.SetState(_Sapi.SAS_STOP)
                self.voice.Speak(whole, flags)
                audio.SetState(_Sapi.SAS_RUN)
                return
        self.voice.Speak(whole, flags)

    def _dropping(self) -> bool:
        """Whether the line being written into the game has been interrupted since it was started."""
        return self.line < self.sapi.generation

    def _to_the_game(self) -> bool:
        """Make the game's own stream the voice's output.  Once, and then left alone until something takes
        the voice back: turning the row off does, and so does the way out."""
        if self.streaming:
            return True
        from . import speech_stream
        self._cut_what_is_playing()                       # Windows is speaking: what it has buffered plays
        self.sink = speech_stream.sink(self.sapi.player().play, self._dropping)   # on after the switch
        # otherwise - 0.2 s of the old line, measured, over the top of the new one
        if self.sink is None:                             # a new one every time: SAPI lets the old one go
            return False                                  # when it takes its card back, and one let go of
        try:                                              # cannot be handed over again
            if self.low is None:
                from comtypes.gen import SpeechLib
                self.low = self.voice.QueryInterface(SpeechLib.ISpVoice)
            self.low.SetOutput(self.sink, False)          # False: it writes in the shape we asked for
        except Exception as exc:
            log.info('SAPI would not write into the game, so its lines are rendered first: %s', exc)
            return False
        self.rendering = False
        self.streaming = True
        self.audio = None                                 # its output is ours now, not the card's
        log.info('SAPI writes into the game as it speaks')
        return True

    def _stream(self, generation: int, body: str, flags: int) -> bool:
        """Have SAPI write the line into the game as it makes it.  False if that cannot be done, and the
        line is rendered into memory instead (`_render`)."""
        if not self.sapi.player().available():            # opened here, so the game never waits for a card
            return False
        if not self._to_the_game():
            return False
        text, template = body
        whole = template % text if template else text
        try:
            if flags & _Sapi.SVSF_PURGE:                  # stop the line before this one being written, and
                self.voice.Speak('', _Sapi.SVSF_ASYNC | _Sapi.SVSF_PURGE)    # only then call this one ours
            self.line = generation                        # (a switch cuts what was playing on its own way)
            self.sink.starting()
            self.voice.Speak(whole, (flags & ~_Sapi.SVSF_PURGE) | _Sapi.SVSF_ASYNC)
        except Exception as exc:
            log.info('SAPI would not speak into the game, so its lines are rendered first: %s', exc)
            self._to_windows()
            return False
        return True

    def _render(self, generation: int, body: str, flags: int) -> bool:
        """Render into memory, a piece at a time, handing each to the card as it is made.  False if that
        cannot be done at all, and the line goes to Windows instead."""
        from .speech_audio import SAPI_FORMAT, without_the_lead_in
        if self.streaming:                                # the stream was given up on: the card comes back
            self._to_windows()
        audio = self.sapi.player()
        if not audio.available():                         # opened here, so the game never waits for a card
            return False
        text, template = body
        flags = flags & ~(_Sapi.SVSF_ASYNC | _Sapi.SVSF_PURGE)   # rendered here, not played to the card
        try:
            for i, piece in enumerate(self.pieces(text)):
                if generation < self.sapi.generation:     # interrupted: the rest of the line is not made
                    return True
                stream = self.client.CreateObject('SAPI.SpMemoryStream')
                shape = stream.Format
                shape.Type = SAPI_FORMAT
                stream.Format = shape
                self.voice.AudioOutputStream = stream
                self.rendering = True
                self.voice.Speak(template % piece if template else piece, flags)
                pcm = self._bytes_of(stream)
                if not i:                                 # the line starts when the voice does, not when
                    pcm = without_the_lead_in(pcm)        # SAPI's silence before it does
                if generation < self.sapi.generation:
                    return True
                audio.play(pcm)
        except Exception as exc:
            log.info('SAPI could not be rendered, so Windows will play it: %s', exc)
            self._to_windows()
            return False
        finally:
            self.audio = None                             # its output stream is ours now, not the card's
        return True

    @staticmethod
    def _bytes_of(stream) -> bytes:
        """The rendered bytes, read out of the stream rather than asked for as an array.

        GetData hands a million samples over one COM element at a time, with the interpreter held the whole
        way: a page of the encyclopedia measured 61 ms that way and 1 ms read through IStream.  The game
        mixes its own sound in Python on the audio thread (the reverb bus), so 61 ms of held interpreter is
        a gap in the arena - which is what it sounded like.
        """
        try:
            from comtypes.gen import SpeechLib
            raw = stream.QueryInterface(SpeechLib.IStream)
            size = int(raw.RemoteSeek(0, 2))              # STREAM_SEEK_END: where the rendering left off
            if size <= 0:
                return b''
            raw.RemoteSeek(0, 0)
            out = raw.RemoteRead(size)
            return bytes(out[0] if isinstance(out, tuple) else out)
        except Exception as exc:                          # no IStream here: the slow way rather than none
            log.debug('speech read through IStream failed, using GetData: %s', exc)
            return bytes(stream.GetData())

    def _to_windows(self) -> None:
        """Give the voice its own output back.

        Rendering points it at a memory stream, and streaming points it at the game's own stream, and
        either way it stays pointed there: a voice left like that speaks into something nobody plays, which
        is silence.  So Windows' path asks for the card back every time, cheaply - the flags mean only the
        first line after a change pays for it.

        The voice is stopped before the stream is taken away from it, which is also what makes this safe to
        do on the way out: letting the stream go while SAPI still holds it ends the process (speech_stream).
        """
        if not self.rendering and not self.streaming:
            return
        try:
            if self.streaming:
                self.voice.Speak('', _Sapi.SVSF_ASYNC | _Sapi.SVSF_PURGE)
                self.sapi.player().stop()                 # and what the game already holds of that line
            self._open_the_card()
            told = self.streaming
            self.rendering = self.streaming = False
            if told:
                log.info('SAPI speaks to Windows again')  # the other side of `_to_the_game`'s line
        except Exception as exc:
            log.info('SAPI could not be given its own output back: %s', exc)


class _BoostThread(threading.Thread):
    """PORT ADDITION: finds out which voices take the rate boost, on a thread of its own and with one voice of its
    own, which is never closed.

    It was done on the game's thread, with a voice made for it and closed after it, and the game froze for good as
    a voice was chosen in Settings (user report, 2026-12-28).  Some voices speak through a helper program and, when
    closed, wait for its pipe to end; a helper started at the same moment, by the voice that speaks, had inherited
    that pipe and held it open, so the wait never ended.  Eloquence, iFlytek and others did it.  Changing the voice
    on one that stays open waits for nothing, so this one is changed and never closed."""

    def __init__(self):
        super().__init__(daemon=True, name='sapi-boost')
        self.queue: 'queue.Queue' = queue.Queue()

    def run(self) -> None:
        voice = None
        while True:
            owner, voice_id = self.queue.get()            # _Sapi or _OneCore, and one of its voices
            try:
                if voice is None:
                    import comtypes
                    comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
                    import comtypes.client
                    voice = comtypes.client.CreateObject('SAPI.SpVoice')
                    voice.AddRef()                        # not closed as the game goes, either
                found = owner.measure_boost(voice, voice_id)
            except Exception as exc:
                log.info('SAPI rate boost not measured: %s', exc)
                found = False
            owner._boost[voice_id or ''] = found


class _Sapi:
    """SAPI 5, with the player's voice, rate, rate boost, pitch and volume.

    Rate (-10 to 10) and volume (0 to 100) are the voice's own properties.  Pitch has none, so it is SAPI's
    XML, <pitch absmiddle> (-10 to 10), and the rate boost is <rate speed="10"> on top of the rate: some
    voices go faster that way than rate 10 allows and some do not, which is measured for each voice
    (boost_supported) rather than assumed.  The XML is sent only while one of them is in use, since some
    voices take XML oddly; otherwise the text goes as plain text (SVSFIsNotXML), never parsed."""

    SVSF_ASYNC = 1                                        # SpeechLib's SpeechVoiceSpeakFlags
    SVSF_PURGE = 2
    SVSF_IS_XML = 8
    SVSF_IS_NOT_XML = 16
    SAS_STOP, SAS_RUN = 1, 3                              # SpeechAudioState: stopping the output stream
    #: whether each voice takes the rate boost (boost_supported), kept for the session: it is the voice's own
    #: fact, whichever speech is using it.  None while _BoostThread is finding out
    _boost: dict = {}
    _boost_thread = None                                  # one for every voice, OneCore's too
    #: whether a new SpVoice is on the voice this one speaks with when none is chosen
    STARTS_ON_DEFAULT = True

    def __init__(self, player=None):
        #: PORT ADDITION: the device the game plays this voice through (speech_audio.py) - the shared one for the
        #: first speech, and one of its own for the second (Speech.second_sapi), so the two voices' lines are
        #: never mixed into one queue or cut off by each other's stops
        self._player = player
        #: what the game's thread asks which voices there are and what Control Panel is set to.  It never speaks
        #: (_SapiThread's does), so the player's settings are not put on it (`configure`)
        self.voice = None
        self.panel_rate, self.panel_volume = 0, 100
        self.config = dict(SAPI_DEFAULTS)
        self._voices = None
        self.thread = None                                # the speaking voice lives there (PORT ADDITION)
        self.generation = 0
        self.spoke = False                                # since its speech last spoke with another (`_speak_with`)
        try:
            import comtypes
            comtypes.CoInitialize()                       # importing it sets COM up only on the thread that
            import comtypes.client                        # does so first, which may be Speech._load_second
            self.voice = comtypes.client.CreateObject('SAPI.SpVoice')
            self.panel_rate, self.panel_volume = int(self.voice.Rate), int(self.voice.Volume)
        except Exception:
            log.info('SAPI not available')
            self.voice = None

    def player(self):
        """The device this voice is played through when the game plays it (Use modern output)."""
        if self._player is None:
            from .speech_audio import SpeechAudio
            self._player = SpeechAudio.shared()
        return self._player

    def voices(self) -> list:
        """(id, name) for every installed voice, in SAPI's own order."""
        if self._voices is None:
            self._voices = []
            if self.voice is not None:
                tokens = self.tokens(self.voice)
                for i in range(tokens.Count):
                    token = tokens.Item(i)
                    self._voices.append((str(token.Id), str(token.GetDescription())))
        return self._voices

    @staticmethod
    def tokens(voice):
        """Every voice there is to choose from, asked for on the thread that made this SpVoice."""
        return voice.GetVoices()

    @classmethod
    def default_token(cls, _voice):
        """The voice spoken with when none is chosen: Control Panel's."""
        import comtypes.client
        return comtypes.client.CreateObject('SAPI.SpVoice').Voice

    @classmethod
    def token_on(cls, voice, voice_id):
        """The token for this voice id, asked of a given SpVoice: COM objects belong to one thread, so the
        speaking thread looks its own up rather than being handed one."""
        tokens = cls.tokens(voice)
        for i in range(tokens.Count):
            if tokens.Item(i).Id == voice_id:
                return tokens.Item(i)
        return None

    def configure(self, voice=None, rate=None, boost=False, pitch=0, volume=None) -> None:
        """The player's settings, handed to the voice that speaks.  They used to be put on this thread's voice as
        well, which has not spoken since the speaking moved to a thread of its own: 50 ms of the game's time,
        keys waiting, as the second speech was made and at every change in Settings (2026-12-28)."""
        self.config = {'voice': voice, 'rate': rate, 'boost': bool(boost), 'pitch': int(pitch or 0),
                       'volume': volume}
        if self.voice is None:
            return
        if self.config['boost']:                          # asked for now rather than at the first line
            self.boost_supported(self.config['voice'])
        if self.thread is not None:                       # and the voice that does the speaking
            self.thread.configure(self.config['voice'], self.rate(), self.volume())

    def rate(self) -> int:
        rate = self.config['rate']
        return self.panel_rate if rate is None else max(-10, min(10, int(rate)))

    def volume(self) -> int:
        volume = self.config['volume']
        return self.panel_volume if volume is None else max(0, min(100, int(volume)))

    def boost_supported(self, voice_id=None) -> bool:
        """Whether this voice (None: Control Panel's) speaks faster with the boost than at rate 10 alone,
        measured once a session by speaking a line into memory both ways.  Never waited for: False until it is
        known, a moment after it is first asked (_BoostThread)."""
        key = voice_id or ''
        if key not in self._boost and self.voice is not None:
            self._boost[key] = None                       # asked for once
            if _Sapi._boost_thread is None:
                _Sapi._boost_thread = _BoostThread()
                _Sapi._boost_thread.start()
            _Sapi._boost_thread.queue.put((type(self), voice_id))
        return bool(self._boost.get(key))

    @classmethod
    def measure_boost(cls, voice, voice_id) -> bool:
        """Speak a line into memory both ways, with the voice kept for it, on the thread that made that voice."""
        import comtypes.client as client
        from comtypes.gen import SpeechLib
        token = cls.token_on(voice, voice_id) if voice_id else None
        voice.Voice = token if token is not None else cls.default_token(voice)
        voice.Rate = 10
        line = 'Reload your weapon and get ready.'

        def length(text, flags) -> int:
            stream = client.CreateObject('SAPI.SpMemoryStream')
            audio_format = client.CreateObject('SAPI.SpAudioFormat')
            audio_format.Type = SpeechLib.SAFT22kHz16BitMono
            stream.Format = audio_format
            voice.AudioOutputStream = stream
            voice.Speak(text, flags)
            return len(_SapiThread._bytes_of(stream))
        plain = length(line, cls.SVSF_IS_NOT_XML)
        boosted = length('<rate speed="10">%s</rate>' % line, cls.SVSF_IS_XML)
        log.info('SAPI rate boost for %s: %s', voice_id or voice.Voice.Id,
                 'yes' if plain and boosted < 0.9 * plain else 'no')
        return bool(plain) and boosted < 0.9 * plain

    def worker(self) -> '_SapiThread':
        """PORT ADDITION: the thread the voice speaks on, started the first time it is wanted."""
        if self.thread is None:
            self.thread = _SapiThread(self)
            self.thread.start()                           # not waited for: the queue keeps the order, and
            if self.config != SAPI_DEFAULTS or not self.STARTS_ON_DEFAULT:   # making a voice took 80 ms here
                self.thread.configure(self.config['voice'], self.rate(), self.volume())
        return self.thread

    @staticmethod
    def modern_audio() -> bool:
        """Settings -> Speech -> Use modern output: whether the game plays SAPI 5 itself."""
        from ..game.parameters import GameParameters
        return GameParameters.shared().modern_audio()

    def speak(self, text: str, interrupt: bool) -> bool:
        if self.voice is None:
            return False
        flags = self.SVSF_ASYNC | (self.SVSF_PURGE if interrupt else 0)
        pitch = self.config['pitch']
        # with the boost until the voice is known not to take it: the player has it on, and it may
        boost = self.config['boost'] and (self.boost_supported(self.config['voice'])
                                          or self._boost.get(self.config['voice'] or '') is None)
        if pitch or boost:
            template = '%s'
            if boost:
                template = '<rate speed="10">%s</rate>' % template
            if pitch:
                template = '<pitch absmiddle="%d">%s</pitch>' % (max(-10, min(10, pitch)), template)
            body = (escape(text), template)               # each piece of it is wrapped the same way
            flags |= self.SVSF_IS_XML
        else:
            body, flags = (text, None), flags | self.SVSF_IS_NOT_XML
        self.spoke = True
        engine = self.modern_audio()                      # the card is opened by the thread, not here
        if interrupt:
            self.generation += 1
            # cut here rather than wait for the thread to wake, and whichever way the row is set
            # now: what is playing may have been started the other way, and it is still playing.
            self.player().stop()
        self.worker().say(body, flags, engine, self.generation)
        return True

    def modern_audio_changed(self) -> None:
        """PORT ADDITION: Settings -> Speech -> Use modern output was pressed.

        Turning it off hands the voice back to Windows now, rather than whenever the next line happens to
        be spoken: the line that says it has been turned off is itself interrupted often enough - by the
        sample line after it, or by the next key - that the hand-back could wait for a line that never
        came, and until then the game was still playing SAPI itself.  Turning it on needs nothing: the
        next line takes the voice over as it is spoken.
        """
        if self.thread is not None and not self.modern_audio():
            self.thread.queue.put(('windows',))

    def stop(self) -> None:
        if self.voice is None:
            return
        self.generation += 1
        self.player().stop()                              # what the game is playing: gone at once
        self.worker().silence(self.generation)

    def shutdown(self) -> None:
        """PORT ADDITION: the game is closing.  Silence the voice and let the card go, so a line still
        waiting is not heard carrying on by itself after the game's own sound has stopped.

        Nothing here waits for anything: the thread is a daemon and is only told, and the voice on this
        side has not spoken since the thread took the speaking over, so there is nothing to purge.  Closing
        is Python work, and the game's own sound is mixed by Python on the audio thread, so every
        millisecond spent here is a millisecond of the arena not being mixed.
        """
        self.generation += 1
        thread, self.thread = self.thread, None
        if thread is not None:
            thread.queue.put(('quit',))                   # a daemon: told, not waited for, except that a
            if thread.streaming:                          # stream of ours in SAPI's hands ends the process
                thread.join(0.25)                         # if it is still there as the game goes (measured:
        self.player().close()                             # the thread is idle, and this costs under a ms)


class _OneCore(_Sapi):
    """PORT ADDITION (user request, 2026-12-29): Windows' OneCore voices, the ones Windows' Settings installs.

    They are kept apart from SAPI 5's, in a list of their own, and SAPI speaks with them all the same once it is
    handed one: everything `_Sapi` does - the thread, Use modern output, the pitch, the rate boost - is theirs too.
    Only what is Control Panel's is not.  Another maker's voice can put itself in the list; the one tried is left out
    by Windows itself, and SAPI cannot speak with it, so only Microsoft's are taken: the same ones Windows offers."""

    CATEGORY = r'HKEY_LOCAL_MACHINE\SOFTWARE\Microsoft\Speech_OneCore\Voices'
    STARTS_ON_DEFAULT = False                             # a new SpVoice is on Control Panel's voice, a SAPI 5 one
    _boost: dict = {}

    def __init__(self, player=None):
        super().__init__(player)
        self.panel_rate, self.panel_volume = 0, 100       # Control Panel's are SAPI 5's
        try:
            if self.voice is not None and not self.tokens(self.voice).Count:
                log.info('no OneCore voices here')
                self.voice = None
        except Exception as exc:                          # a Windows without them
            log.info('OneCore voices not available: %s', exc)
            self.voice = None

    @classmethod
    def _category(cls):
        import comtypes.client
        category = comtypes.client.CreateObject('SAPI.SpObjectTokenCategory')
        category.SetId(cls.CATEGORY, False)
        return category

    @classmethod
    def tokens(cls, _voice):
        return cls._category().EnumerateTokens('Vendor=Microsoft')

    @classmethod
    def default_token(cls, voice):
        """The voice chosen in Windows' Settings, under Speech, or the first there is."""
        try:
            token = cls.token_on(voice, cls._category().Default)
        except Exception as exc:                          # none is set, or it has gone
            log.debug('no default OneCore voice: %s', exc)
            token = None
        return token if token is not None else cls.tokens(voice).Item(0)


class _NoReaders:
    """The Mac has no Prism: VoiceOver is spoken to directly, as NVDA is on Windows."""
    ctx = None
    reader = None

    def current(self, only=None):
        return None

    def speak(self, text: str, interrupt: bool, only=None, braille=None) -> bool:
        return False

    def stop(self) -> None:
        pass


class Speech:
    """Everything the game says.  PORT ADDITION (user request, 2026-10-03): two speeches.

    The first says everything - the menus, the hints, the pause menu, Settings - through Speech output (`choice`)
    and SAPI 5's settings (`sapi`).  The second has an output and SAPI 5 settings of its own (`second_choice`,
    `second_sapi`), and while the Speech tab's Use second speech is on (`second_on`) it reads what is read during
    a game: the Extra mode's story and its epilogue, the tutorial's lines and the game's announcements, such as
    the weapons a wave hands over.  All of that goes through one door, `speak_in_game`, and so should anything
    added later that reads text out during a game; with Use second speech off it is `speak`, exactly as before.

    Two voices at once: a screen reader is the same one for both, system-wide - NVDA through the same controller
    client, the others through the same Prism context - so its lines simply go to it, and one that interrupts
    cuts what it is saying, as it always has.  SAPI 5 is two voices (`_Sapi`), each with its own thread, its own
    settings and its own device for Use modern output, so neither cuts the other off; on the Mac, two system
    voices.  Windows OneCore is two voices more in the same way (`_OneCore`), and a speech that changes from one of
    its two to the other cuts the first (`_speak_with`).  A line interrupts only the output it is sent to.  A key in
    the menus cuts the first speech's own voice (`interrupt_sapi`) and Control the first speech (`stop`); the second
    is stopped only by the game, when a part of the story is skipped or paused (`stop_in_game`).
    """
    _shared: 'Speech | None' = None

    @classmethod
    def shared(cls) -> 'Speech':
        if cls._shared is None:
            cls._shared = Speech()
        return cls._shared

    def __init__(self):
        if host.MAC:
            from .macspeech import VoiceOver
            self.nvda = VoiceOver()                       # the screen reader spoken to directly
        else:
            self.nvda = _Nvda()
        self._readers = None
        self._sapi = None
        self.choice = 'auto'                              # Speech output (OUTPUTS), set from the settings
        self.sapi_config = dict(SAPI_DEFAULTS)            # SAPI 5's voice and the rest, likewise
        self.onecore_config = dict(SAPI_DEFAULTS)         # and OneCore's, which are kept apart
        self._onecore = None
        self._silent = False                              # the chosen one could not speak the last line
        #: PORT ADDITION: how many lines have been spoken or stopped, so that a hint waiting to be read can
        #: tell that something else has been said since (ui/reading.py)
        self.lines = 0
        # PORT ADDITION (user request, 2026-10-03): the second speech, set from the settings like the first
        self.second_on = False                            # Use second speech: whether it reads in-game text
        self.second_choice = 'auto'                       # its Speech output
        self.second_config = dict(SAPI_DEFAULTS)          # its SAPI 5 voice and the rest
        self.second_onecore_config = dict(SAPI_DEFAULTS)
        self._second_sapi = None
        self._second_onecore = None
        self._second_player = None                        # the device both of its own voices are played through
        self._second_silent = False

    @property
    def readers(self) -> _Readers:
        if self._readers is None:
            self._readers = _NoReaders() if host.MAC else _Readers()
        return self._readers

    @property
    def sapi(self) -> _Sapi:
        if self._sapi is None:
            if host.MAC:
                from .macspeech import SystemVoice
                self._sapi = SystemVoice()
            else:
                self._sapi = _Sapi()
            self._sapi.configure(**self.sapi_config)
        return self._sapi

    def configure_sapi(self, **config) -> None:
        """SAPI 5's voice, rate, boost, pitch and volume (SAPI_DEFAULTS), from the settings."""
        self.sapi_config = dict(SAPI_DEFAULTS, **config)
        configure = getattr(self._sapi, 'configure', None)
        if configure is not None:
            configure(**self.sapi_config)

    @property
    def onecore(self) -> _OneCore:
        """PORT ADDITION (user request, 2026-12-29): Windows' OneCore voice, made the first time it is wanted."""
        if self._onecore is None:
            self._onecore = _OneCore()
            self._onecore.configure(**self.onecore_config)
        return self._onecore

    def configure_onecore(self, **config) -> None:
        """OneCore's voice, rate, boost, pitch and volume, from the settings."""
        self.onecore_config = dict(SAPI_DEFAULTS, **config)
        if self._onecore is not None:
            self._onecore.configure(**self.onecore_config)

    @staticmethod
    def _speak_with(voice, other, text: str, interrupt: bool) -> bool:
        """A line for one of a speech's own voices.  What it was saying with the `other`, before its Speech output was
        changed, stops first: each voice cuts only its own lines, and the two would be heard together."""
        if other is not None and other.spoke:
            other.spoke = False
            other.stop()
        return voice.speak(text, interrupt)

    # --- the second speech (PORT ADDITION, user request, 2026-10-03) -----------------------------------------
    @property
    def second_sapi(self) -> _Sapi:
        """The second speech's SAPI 5 voice - the Mac's system voice there - made the first time it is wanted:
        a voice of its own, with its own settings and, for Use modern output, its own device."""
        if self._second_sapi is None:
            if host.MAC:
                from .macspeech import SystemVoice
                self._second_sapi = SystemVoice()
            else:
                self._second_sapi = _Sapi(player=self._second_device())
            self._second_sapi.configure(**self.second_config)
        return self._second_sapi

    @property
    def second_onecore(self) -> _OneCore:
        """The second speech's OneCore voice, made as `second_sapi` is."""
        if self._second_onecore is None:
            self._second_onecore = _OneCore(player=self._second_device())
            self._second_onecore.configure(**self.second_onecore_config)
        return self._second_onecore

    def _second_device(self):
        if self._second_player is None:
            from .speech_audio import SpeechAudio
            self._second_player = SpeechAudio()
        return self._second_player

    def made_second(self):
        """The second speech's voice if it has been made, else None - asking makes nothing."""
        return self._second_sapi

    def prepare_second(self) -> None:
        """PORT ADDITION (user report, 2026-10-03): make the second speech's voice now, while nothing is
        waiting on it, when its Speech output is SAPI 5 or OneCore.  Made on first need, it was made as Second speech
        settings opened - its voice, its device and the rate boost measured, a third of a second on Windows -
        and the page came up that much late.  The app asks while the logo is showing (`App`).

        On Windows the slow part is done on a thread of its own (user report, 2026-11-02): done here it held
        the game for a third of a second, and for two on the day's first start, with the disk cold, and a key
        pressed meanwhile waited for it - a lag once, on opening the game.  COM objects belong to the thread
        that makes them, so the voice the game keeps is still made here; what takes the time, loading the
        library, needs nothing of it (`_load_second`), and the rate boost has a thread of its own
        (`_BoostThread`).  What is left here is about 25 ms."""
        if self.second_choice == 'onecore':
            made = self._second_onecore
        elif self.second_choice == 'sapi':
            made = self._second_sapi
        else:
            return
        if made is not None:
            return
        if host.MAC:                                      # its system voice takes no COM: made as it was
            self._make_second()
            return
        threading.Thread(target=self._load_second, name='second-speech-load', daemon=True).start()

    def _load_second(self) -> None:
        """On its own thread: the library loaded, with a voice that never speaks; then back to the game's thread to
        make the voice.  Should the game ask for the voice sooner, it is made there as ever, waiting only for the
        import in progress."""
        try:
            import comtypes
            comtypes.CoInitialize()                       # in case another thread imported it first
            import comtypes.client
            comtypes.client.CreateObject('SAPI.SpVoice')
        except Exception:
            log.exception('the second speech could not be loaded')
        from .runloop import RunLoop
        RunLoop.main().call_soon_threadsafe(self._make_second)

    def _make_second(self) -> None:
        try:
            voice = self.second_onecore if self.second_choice == 'onecore' else self.second_sapi
            voice.boost_supported(voice.config['voice'])  # what the page asks first
        except Exception:
            log.exception('the second speech could not be prepared')

    def configure_second_sapi(self, **config) -> None:
        """The second speech's voice, rate, boost, pitch and volume, from the settings."""
        self.second_config = dict(SAPI_DEFAULTS, **config)
        if self._second_sapi is not None:
            self._second_sapi.configure(**self.second_config)

    def configure_second_onecore(self, **config) -> None:
        self.second_onecore_config = dict(SAPI_DEFAULTS, **config)
        if self._second_onecore is not None:
            self._second_onecore.configure(**self.second_onecore_config)

    def speak_in_game(self, text, interrupt: bool = True, braille=None) -> None:
        """PORT ADDITION (user request, 2026-10-03): the one door for text read out during a game - the Extra
        mode's story and its epilogue, the tutorial's lines, the game's announcements (the weapons a wave hands
        over, the opener's way to skip) and the challenge timer.  The second speech reads them while Use second
        speech is on; otherwise this is `speak`, the first speech, exactly as before.  Anything added later that
        reads text out during a game comes through here, and is timed by `reading.in_game_speech`'s
        measurement."""
        if self.second_on:
            self.speak_second(text, interrupt, braille)
        else:
            self.speak(text, interrupt, braille)

    def speak_second(self, text, interrupt: bool = True, braille=None) -> None:
        """A line for the second speech, whether Use second speech is on or not: its Settings rows and its
        calibration speak through it.  `braille` as for `speak`, for a screen reader."""
        if not text:
            return
        self.lines += 1
        text = localization.translate(str(text))
        if braille:
            braille = localization.translate(str(braille))
        log.debug('speak (second): %s', text)
        choice = self.second_choice
        if choice not in PRISM_NAMES and choice != SCREEN_READER and choice not in OWN_VOICES:
            if self.nvda.speak(text, interrupt, braille):
                return
            if self.readers.speak(text, interrupt, braille=braille):
                return
            self._speak_with(self.second_sapi, self._second_onecore, text, interrupt)
            return
        if choice == SCREEN_READER:
            spoken = self.nvda.speak(text, interrupt, braille)
        elif choice == 'sapi':
            spoken = self._speak_with(self.second_sapi, self._second_onecore, text, interrupt)
        elif choice == 'onecore':
            spoken = self._speak_with(self.second_onecore, self._second_sapi, text, interrupt)
        else:
            spoken = self.readers.speak(text, interrupt, PRISM_NAMES[choice], braille)
        if spoken == self._second_silent:
            self._second_silent = not spoken
            log.info('second speech: %s %s', dict(OUTPUTS)[choice],
                     'is not running: the second speech is silent until it is' if self._second_silent
                     else 'speaks again')

    def screen_reader_running(self) -> bool:
        """UIAccessibilityIsVoiceOverRunning() equivalent: always, in the port.

        The original takes its VoiceOver branches - the accessible screens, the spoken game view, Button
        mode on a new profile - only while VoiceOver is on; the other branches are its sighted game, which
        the port has not ported, since it has nothing to look at.  Every screen here is spoken - by NVDA,
        by another screen reader through Prism, or by SAPI 5 - so the VoiceOver branches are always the ones
        taken.  This used to ask whether NVDA was running, which sent a player on SAPI 5 down the sighted
        path: "ADChallengeSelectorViewController is not ported yet" on opening a world's challenges, and
        a game that was not described."""
        return True

    def speak(self, text, interrupt: bool = True, braille=None) -> None:
        """`braille`, PORT ADDITION: what a braille display shows instead of the line - an item with its hint,
        which is spoken after a pause (ui/reading.py) - or '' to leave the display as it is.  Only a screen
        reader has a display; the voices take no notice of it."""
        if not text:
            return
        self.lines += 1
        text = localization.translate(str(text))          # PORT ADDITION: the player's chosen language
        if braille:
            braille = localization.translate(str(braille))
        log.debug('speak: %s', text)
        choice = self.choice
        if choice not in PRISM_NAMES and choice != SCREEN_READER and choice not in OWN_VOICES:
            self._speak_automatic(text, interrupt, braille)
            return
        if choice == SCREEN_READER:
            spoken = self.nvda.speak(text, interrupt, braille)
        elif choice == 'sapi':
            spoken = self._speak_with(self.sapi, self._onecore, text, interrupt)
        elif choice == 'onecore':
            spoken = self._speak_with(self.onecore, self._sapi, text, interrupt)
        else:
            spoken = self.readers.speak(text, interrupt, PRISM_NAMES[choice], braille)
        if spoken == self._silent:                        # said once, as it starts or stops
            self._silent = not spoken
            log.info('speech: %s %s', dict(OUTPUTS)[choice],
                     'is not running: the game is silent until it is' if self._silent else 'speaks again')

    def speak_automatic(self, text, interrupt: bool = True) -> None:
        """The first of NVDA, another screen reader and SAPI 5 that can speak, whatever Speech output says.
        The game speaks this way on Automatic, and Settings says through it that a chosen screen reader
        is not running, which it could not say through that one."""
        self.lines += 1
        self._speak_automatic(text, interrupt)

    def _speak_automatic(self, text, interrupt: bool, braille=None) -> None:
        if self.nvda.speak(text, interrupt, braille):
            return
        if self.readers.speak(text, interrupt, braille=braille):
            return
        self._speak_with(self.sapi, self._onecore, text, interrupt)

    def automatic_output(self) -> str:
        """What Automatic speaks through right now, without speaking: 'nvda' ('voiceover' on the Mac),
        another screen reader's Prism name, or 'sapi'."""
        if self.nvda.running():
            return SCREEN_READER
        reader = self.readers.current()
        return reader.name if reader is not None else 'sapi'

    def can_speak(self, choice: str) -> bool:
        """Whether this Speech output choice can speak right now."""
        if choice == 'auto':
            return True
        if choice == SCREEN_READER:
            return self.nvda.running()
        if choice == 'sapi':
            return self.sapi.voice is not None
        if choice == 'onecore':                           # not on a Windows without such voices
            return self.onecore.voice is not None
        return self.readers.current(PRISM_NAMES.get(choice)) is not None

    def shutdown(self) -> None:
        """PORT ADDITION: the game is closing: stop speaking and let go of what speech has opened, before
        the engine goes.  A line still waiting was heard carrying on by itself after the game had fallen
        silent, and then the window closed on top of it."""
        # only what has actually been used: `sapi` and `readers` make their own on being asked for, and building
        # Prism to tell it to stop took 80 ms
        for name, voice in (('sapi', self._sapi), ('onecore', self._onecore), ('second sapi', self._second_sapi),
                            ('second onecore', self._second_onecore)):
            try:
                if voice is not None:
                    voice.shutdown()
            except Exception:
                log.exception('the speech card was not closed cleanly (%s)', name)
        try:
            self.nvda.stop()
            if self._readers is not None:
                self._readers.stop()
        except Exception:
            log.debug('a screen reader would not stop on the way out')

    def modern_audio_changed(self) -> None:
        """PORT ADDITION: Settings -> Speech -> Use modern output was pressed (user request).  Only what
        has been built is told: a game that has never spoken through SAPI has nothing to hand back."""
        for voice in (self._sapi, self._onecore, self._second_sapi, self._second_onecore):
            changed = getattr(voice, 'modern_audio_changed', None)
            if changed is not None:                       # one row for all of them
                changed()

    def interrupt_sapi(self) -> None:
        """PORT ADDITION: cut what SAPI 5 (or OneCore) is saying, whoever is speaking now (user request).

        `stop` asks whoever speaks *now*, which is the wrong question while a line is in the air: changing
        Speech output from SAPI 5 to Automatic left SAPI's line playing to the end, since by then Automatic
        was NVDA and NVDA was not saying anything.  The menus call this on every key, so a line the game is
        playing itself is never left running by a key that has moved on (ui/host.py).
        """
        from .speech_audio import SpeechAudio
        SpeechAudio.shared().stop()                       # what the game is playing: gone at once
        for voice in (self._sapi, self._onecore):         # and what it was about to say
            if voice is not None and getattr(voice, 'thread', None) is not None:
                voice.stop()
        # Not the second speech's voice (user request, 2026-10-03): it reads what is said during a game, and a
        # key pressed to play must not cut a line a player needs to hear.  It plays on its own player, which the
        # line above does not reach.

    def stop(self) -> None:
        self.lines += 1                                   # PORT ADDITION: a hint waiting is not read now
        choice = self.choice
        if choice == SCREEN_READER:
            if self.nvda.running():
                self.nvda.stop()
        elif choice == 'sapi':
            if self._sapi is not None:
                self._sapi.stop()
        elif choice == 'onecore':
            if self._onecore is not None:
                self._onecore.stop()
        elif choice in PRISM_NAMES:
            if self._readers is not None:
                self._readers.stop()
        elif self.nvda.running():
            self.nvda.stop()
        elif self._readers is not None and self._readers.reader is not None:
            self._readers.stop()
        elif self._sapi is not None:
            self._sapi.stop()
        # Not the second speech (user request, 2026-10-03): Control stops the first, and the second reads what is
        # said during a game, which nobody should miss.  When both speak through the same screen reader, stopping
        # it stops both: they are one voice then.

    def stop_in_game(self) -> None:
        """PORT ADDITION (user request, 2026-10-03): stop what is being read during a game (`speak_in_game`) - a
        part of the Extra mode's story, skipped or paused (`ChallengeGameplayController.narrate`).  With Use
        second speech off that is the first speech, and this is `stop`; with it on, the second, which nothing a
        player presses stops - this is the one way to it, and only the game asks."""
        if not self.second_on:
            self.stop()
            return
        self.lines += 1
        choice = self.second_choice
        if choice == SCREEN_READER:
            if self.nvda.running():
                self.nvda.stop()
        elif choice == 'sapi':
            if self._second_sapi is not None:
                self._second_sapi.stop()
        elif choice == 'onecore':
            if self._second_onecore is not None:
                self._second_onecore.stop()
        elif choice in PRISM_NAMES:
            if self._readers is not None:
                self._readers.stop()
        elif self.nvda.running():                         # Automatic, as `speak_second` chooses
            self.nvda.stop()
        elif self._readers is not None and self._readers.reader is not None:
            self._readers.stop()
        elif self._second_sapi is not None:
            self._second_sapi.stop()
