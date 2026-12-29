import asyncio
import array
import base64
import os
import subprocess
import tempfile
import time
import wave
from collections import deque

import httpx
import imageio_ffmpeg
from pytgcalls import filters
from pytgcalls.types import Device, Direction, ExternalMedia, MediaStream, RecordStream
from pytgcalls.types.raw import AudioParameters


SAMPLE_RATE = 48000
CHANNELS = 2
FRAME_MS = 10
FRAME_BYTES = SAMPLE_RATE * 2 * CHANNELS * FRAME_MS // 1000
SILENCE_FRAME = bytes(FRAME_BYTES)
DEFAULT_FRAME_TIMEOUT_SECONDS = 120


class OwnerConversation:
    def __init__(self, calls, owner_id, brain_base, secret):
        self.calls = calls
        self.owner_id = int(owner_id)
        self.brain_base = brain_base.rstrip("/")
        self.secret = secret
        self.active = False
        self.state = "idle"
        self.queue = asyncio.Queue(maxsize=1200)
        self.pump_task = None
        self.turn_task = None
        self.monitor_task = None
        self.capture = []
        self.preroll = deque(maxlen=18)
        self.active_frames = 0
        self.quiet_frames = 0
        self.loud_frames = 0
        self.noise_floor = 180.0
        self.speaking = False
        self.processing = False
        self.last_frame_log = 0.0
        self.started_at = None
        self.last_frame_at = None
        self.turn_count = 0
        self.stop_reason = None

    def frame_timeout_seconds(self):
        try:
            configured = int(os.getenv("ULTRON_CALL_FRAME_TIMEOUT_SECONDS", DEFAULT_FRAME_TIMEOUT_SECONDS))
        except (TypeError, ValueError):
            configured = DEFAULT_FRAME_TIMEOUT_SECONDS
        return max(30, min(configured, 600))

    def is_stale(self, now=None):
        if not self.active:
            return True
        reference = self.last_frame_at or self.started_at
        if reference is None:
            return True
        return (now or time.time()) - reference > self.frame_timeout_seconds()

    async def start(self, audio_segments):
        if self.active:
            raise RuntimeError("An owner conversation is already active")
        self.active = True
        self.state = "connecting"
        self.started_at = time.time()
        self.last_frame_at = self.started_at
        self.stop_reason = None
        self.queue = asyncio.Queue(maxsize=1200)
        try:
            audio_parameters = AudioParameters(bitrate=SAMPLE_RATE, channels=CHANNELS)
            await self.calls.play(
                self.owner_id,
                MediaStream(
                    ExternalMedia.AUDIO,
                    audio_parameters,
                ),
            )
            # PyTgCalls only emits incoming microphone StreamFrames after
            # recording is enabled for the active call. Playback alone is
            # one-way audio and never starts the capture stream.
            await self.calls.record(
                self.owner_id,
                RecordStream(True, audio_parameters),
            )
            print("ULTRON call microphone recording enabled for incoming audio.")
            self.pump_task = asyncio.create_task(self._output_pump())
            self.monitor_task = asyncio.create_task(self._monitor_connection())
            self.state = "listening"
            for encoded in audio_segments:
                raw = base64.b64decode(encoded, validate=True)
                if not raw.startswith(b"RIFF") or len(raw) > 6 * 1024 * 1024:
                    raise ValueError("Opening audio must be a WAV file under 6 MB")
                pcm = await asyncio.to_thread(self._wav_to_pcm, raw)
                await self._queue_pcm(pcm)
            print("ULTRON owner call started; incoming audio watchdog enabled.")
            return {"ok": True, "status": "conversation_active"}
        except Exception:
            await self.stop(leave_call=True, reason="startup_failed")
            raise

    async def _monitor_connection(self):
        try:
            while self.active:
                await asyncio.sleep(10)
                if self.is_stale():
                    age = round(time.time() - (self.last_frame_at or self.started_at or time.time()))
                    print(f"ULTRON call watchdog: no incoming audio frames for {age}s; releasing stale call.")
                    await self.stop(leave_call=True, reason="incoming_audio_timeout")
                    return
        except asyncio.CancelledError:
            raise
        except Exception as error:
            print("ULTRON call watchdog failed; forcing call cleanup:", type(error).__name__, str(error)[:180])
            await self.stop(leave_call=True, reason="watchdog_error")

    def _wav_to_pcm(self, wav_bytes):
        ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        result = subprocess.run(
            [ffmpeg, "-hide_banner", "-loglevel", "error", "-i", "pipe:0",
             "-vn", "-f", "s16le", "-acodec", "pcm_s16le", "-ar", str(SAMPLE_RATE),
             "-ac", str(CHANNELS), "pipe:1"],
            input=wav_bytes, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            timeout=45, check=True,
        )
        return result.stdout

    def _clean_wav(self, pcm):
        temp = tempfile.NamedTemporaryFile(prefix="ultron-in-", suffix=".wav", delete=False)
        path = temp.name
        temp.close()
        try:
            with wave.open(path, "wb") as wav:
                wav.setnchannels(CHANNELS)
                wav.setsampwidth(2)
                wav.setframerate(SAMPLE_RATE)
                wav.writeframes(pcm)
            with open(path, "rb") as source:
                return source.read()
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass

    def _rms(self, frame):
        usable = frame[:len(frame) - (len(frame) % 2)]
        if not usable:
            return 0.0
        samples = array.array("h")
        samples.frombytes(usable)
        if not samples:
            return 0.0
        total = sum(int(value) * int(value) for value in samples)
        return (total / len(samples)) ** 0.5

    async def on_frames(self, update):
        if not self.active or int(getattr(update, "chat_id", 0)) != self.owner_id:
            return
        self.last_frame_at = time.time()
        for item in getattr(update, "frames", []):
            frame = bytes(getattr(item, "frame", b""))
            if not frame:
                continue
            now = time.time()
            if now - self.last_frame_log > 15:
                self.last_frame_log = now
                print("ULTRON call audio frames received:", len(frame), "bytes")
            await self._consume_frame(frame)

    async def _consume_frame(self, frame):
        level = self._rms(frame)
        threshold = max(520.0, self.noise_floor * 2.8)
        if not self.speaking and not self.processing and level < threshold:
            self.noise_floor = (self.noise_floor * 0.96) + (level * 0.04)
        voiced = level >= threshold
        self.preroll.append(frame)

        if voiced:
            self.loud_frames += 1
            self.quiet_frames = 0
            if not self.speaking and self.loud_frames >= 3:
                self.speaking = True
                self.processing = False
                self.state = "listening"
                if self.turn_task and not self.turn_task.done():
                    self.turn_task.cancel()
                self._clear_output()
                self.capture = list(self.preroll)
                self.active_frames = len(self.capture)
                print("ULTRON call: user speech detected; assistant playback interrupted.")
            elif self.speaking:
                self.capture.append(frame)
                self.active_frames += 1
        else:
            self.loud_frames = 0
            if self.speaking:
                self.capture.append(frame)
                self.active_frames += 1
                self.quiet_frames += 1
                if self.quiet_frames >= 65 or self.active_frames >= 1800:
                    await self._finish_capture()

    async def _finish_capture(self):
        if not self.speaking:
            return
        pcm = b"".join(self.capture)
        self.capture = []
        self.speaking = False
        self.quiet_frames = 0
        self.active_frames = 0
        self.loud_frames = 0
        if len(pcm) < FRAME_BYTES * 18:
            self.state = "listening"
            return
        self.processing = True
        self.state = "thinking"
        self.turn_task = asyncio.create_task(self._process_turn(pcm))

    def _clear_output(self):
        while not self.queue.empty():
            try:
                self.queue.get_nowait()
                self.queue.task_done()
            except asyncio.QueueEmpty:
                break
        self.state = "listening"

    async def _queue_pcm(self, pcm):
        chunk_size = FRAME_BYTES
        usable = len(pcm) - (len(pcm) % chunk_size)
        for offset in range(0, usable, chunk_size):
            if not self.active:
                return
            try:
                self.queue.put_nowait(pcm[offset:offset + chunk_size])
            except asyncio.QueueFull:
                print("ULTRON call output queue full; dropping remaining speech frames.")
                break
        if usable:
            self.state = "speaking"

    async def _output_pump(self):
        try:
            while self.active:
                try:
                    chunk = await asyncio.wait_for(self.queue.get(), timeout=0.01)
                    self.queue.task_done()
                    await self.calls.send_frame(self.owner_id, Device.MICROPHONE, chunk)
                    if self.queue.empty() and not self.speaking and not self.processing:
                        self.state = "listening"
                except asyncio.TimeoutError:
                    await self.calls.send_frame(self.owner_id, Device.MICROPHONE, SILENCE_FRAME)
                except asyncio.CancelledError:
                    raise
                except Exception as error:
                    print("ULTRON call output error:", type(error).__name__, str(error)[:160])
                    await asyncio.sleep(0.1)
        except asyncio.CancelledError:
            pass

    async def _process_turn(self, pcm):
        started = time.time()
        try:
            wav_bytes = await asyncio.to_thread(self._clean_wav, pcm)
            ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
            filtered = await asyncio.to_thread(
                subprocess.run,
                [ffmpeg, "-hide_banner", "-loglevel", "error", "-i", "pipe:0",
                 "-af", "highpass=f=90,lowpass=f=7600,afftdn=nf=-25,dynaudnorm=f=150:g=7",
                 "-ar", "16000", "-ac", "1", "-f", "wav", "pipe:1"],
                input=wav_bytes, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                timeout=45, check=True,
            )
            async with httpx.AsyncClient(timeout=httpx.Timeout(120.0)) as client:
                response = await client.post(
                    self.brain_base + "/owner-call-turn",
                    headers={"X-ULTRON-GATEWAY-SECRET": self.secret},
                    json={"chat_id": str(self.owner_id), "audio_base64": base64.b64encode(filtered.stdout).decode("ascii")},
                )
            if response.status_code != 200:
                raise RuntimeError("Brain returned HTTP " + str(response.status_code) + ": " + response.text[:180])
            payload = response.json()
            if payload.get("ignored"):
                print("ULTRON call: no clear speech in captured segment.")
                self.state = "listening"
                return
            if not payload.get("ok"):
                raise RuntimeError(payload.get("error") or "Brain rejected the call turn")
            self.turn_count += 1
            print("ULTRON call turn", self.turn_count, "completed in", round(time.time() - started, 2), "seconds.")
            for encoded in payload.get("audio_segments_base64", [])[:4]:
                raw = base64.b64decode(encoded, validate=True)
                if not raw.startswith(b"RIFF") or len(raw) > 6 * 1024 * 1024:
                    continue
                pcm_out = await asyncio.to_thread(self._wav_to_pcm, raw)
                await self._queue_pcm(pcm_out)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            print("ULTRON call turn failed:", type(error).__name__, str(error)[:220])
        finally:
            self.processing = False
            if self.active and not self.speaking and self.queue.empty():
                self.state = "listening"

    async def stop(self, leave_call=True, reason="requested"):
        if not self.active and self.state == "ended":
            return
        self.active = False
        self.state = "ending"
        self.stop_reason = reason
        current = asyncio.current_task()
        tasks = (self.turn_task, self.pump_task, self.monitor_task)
        for task in tasks:
            if task and task is not current and not task.done():
                task.cancel()
        for task in tasks:
            if task and task is not current:
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass
        self.turn_task = None
        self.pump_task = None
        self.monitor_task = None
        self.capture = []
        self.speaking = False
        self.processing = False
        self._clear_output()
        if leave_call:
            try:
                await self.calls.leave_call(self.owner_id)
            except Exception as error:
                print("ULTRON call cleanup leave_call:", type(error).__name__, str(error)[:140])
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(5.0)) as client:
                response = await client.post(
                    self.brain_base + "/owner-call-ended",
                    headers={"X-ULTRON-GATEWAY-SECRET": self.secret},
                    json={"chat_id": str(self.owner_id), "reason": str(reason)[:80]},
                )
                if response.status_code != 200:
                    print("ULTRON call history finalization returned HTTP", response.status_code)
        except Exception as error:
            print("ULTRON call history finalization could not reach Brain:", type(error).__name__, str(error)[:140])
        self.state = "ended"
        print("ULTRON owner call ended:", reason)


class ConversationManager:
    def __init__(self):
        self.calls = None
        self.engine = None
        self.owner_id = None
        self.brain_base = None
        self.secret = None
        self._lock = asyncio.Lock()

    def register(self, calls, owner_id, brain_url, secret):
        self.calls = calls
        self.owner_id = str(owner_id)
        self.brain_base = str(brain_url).rsplit("/", 1)[0].rstrip("/")
        self.secret = secret

        @calls.on_update(filters.stream_frame(Direction.INCOMING, Device.MICROPHONE))
        async def handle_incoming_frames(client, update):
            if self.engine:
                await self.engine.on_frames(update)

    async def start(self, owner_id, segments):
        if str(owner_id) != self.owner_id:
            raise PermissionError("Conversation calls are restricted to the owner")
        async with self._lock:
            if self.engine and self.engine.active:
                if self.engine.is_stale():
                    print("ULTRON call manager: reclaiming stale conversation before new call.")
                    await self.engine.stop(leave_call=True, reason="stale_session_reclaimed")
                    self.engine = None
                else:
                    raise RuntimeError("An owner conversation is already active")
            self.engine = OwnerConversation(self.calls, int(owner_id), self.brain_base, self.secret)
            try:
                return await self.engine.start(segments)
            except Exception:
                self.engine = None
                raise

    async def stop(self, owner_id):
        if str(owner_id) != self.owner_id:
            raise PermissionError("Conversation calls are restricted to the owner")
        async with self._lock:
            if self.engine:
                await self.engine.stop(leave_call=True, reason="owner_hangup")
                self.engine = None


conversation_manager = ConversationManager()
