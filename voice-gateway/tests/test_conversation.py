import array
import asyncio
import sys
import types
import unittest
from unittest.mock import AsyncMock


# Keep these unit tests dependency-light: the production dependencies are
# exercised by Render, while this suite checks the local audio state machine.
pytgcalls = types.ModuleType("pytgcalls")
pytgcalls.filters = types.SimpleNamespace(stream_frame=lambda *args: None)
pytgcalls_types = types.ModuleType("pytgcalls.types")


class Device:
    MICROPHONE = 1


class Direction:
    INCOMING = 1


class ExternalMedia:
    AUDIO = 1


class MediaStream:
    def __init__(self, *args, **kwargs):
        pass


class RecordStream:
    def __init__(self, *args, **kwargs):
        pass


pytgcalls_types.Device = Device
pytgcalls_types.Direction = Direction
pytgcalls_types.ExternalMedia = ExternalMedia
pytgcalls_types.MediaStream = MediaStream
pytgcalls_types.RecordStream = RecordStream
pytgcalls_raw = types.ModuleType("pytgcalls.types.raw")
pytgcalls_raw.AudioParameters = lambda **kwargs: None
sys.modules.setdefault("pytgcalls", pytgcalls)
sys.modules.setdefault("pytgcalls.types", pytgcalls_types)
sys.modules.setdefault("pytgcalls.types.raw", pytgcalls_raw)
sys.modules.setdefault("httpx", types.SimpleNamespace(AsyncClient=object))
sys.modules.setdefault("imageio_ffmpeg", types.SimpleNamespace(get_ffmpeg_exe=lambda: "ffmpeg"))

sys.path.insert(0, "voice-gateway")
from conversation import DEFAULT_FRAME_TIMEOUT_SECONDS, FRAME_BYTES, OwnerConversation


def pcm_frame(amplitude):
    values = array.array("h", [amplitude] * (FRAME_BYTES // 2))
    return values.tobytes()


class ConversationAudioTests(unittest.TestCase):
    def test_call_start_enables_incoming_microphone_recording(self):
        class FakeCalls:
            def __init__(self):
                self.played = False
                self.recorded = False
                self.left = False

            async def play(self, chat_id, stream):
                self.played = True

            async def record(self, chat_id, stream):
                self.recorded = True

            async def send_frame(self, *args):
                pass

            async def leave_call(self, chat_id):
                self.left = True

        async def run():
            calls = FakeCalls()
            engine = OwnerConversation(calls, 123, 'https://example.invalid', 'secret')
            result = await engine.start([])
            self.assertTrue(result['ok'])
            self.assertTrue(calls.played)
            self.assertTrue(calls.recorded)
            await engine.stop(leave_call=True)
            self.assertTrue(calls.left)

        asyncio.run(run())

    def test_rms_detects_speech_level_audio(self):
        engine = OwnerConversation(None, 123, "https://example.invalid", "secret")
        self.assertGreater(engine._rms(pcm_frame(1800)), 1700)
        self.assertEqual(engine._rms(pcm_frame(0)), 0)

    def test_user_speech_clears_pending_assistant_audio(self):
        async def run():
            engine = OwnerConversation(None, 123, "https://example.invalid", "secret")
            engine.active = True
            engine.queue.put_nowait(b"assistant audio")
            frame = pcm_frame(1800)
            await engine._consume_frame(frame)
            await engine._consume_frame(frame)
            await engine._consume_frame(frame)
            self.assertTrue(engine.speaking)
            self.assertTrue(engine.queue.empty())
            self.assertEqual(engine.state, "listening")
        asyncio.run(run())

    def test_silence_endpoints_a_user_utterance(self):
        async def run():
            engine = OwnerConversation(None, 123, "https://example.invalid", "secret")
            engine.speaking = True
            engine.capture = [pcm_frame(1800)]
            engine._finish_capture = AsyncMock()
            for _ in range(65):
                await engine._consume_frame(pcm_frame(0))
            engine._finish_capture.assert_awaited_once()
        asyncio.run(run())

    def test_call_session_expires_without_incoming_frames(self):
        engine = OwnerConversation(None, 123, "https://example.invalid", "secret")
        engine.active = True
        engine.started_at = 1000
        engine.last_frame_at = 1000
        self.assertTrue(engine.is_stale(now=1000 + DEFAULT_FRAME_TIMEOUT_SECONDS + 1))

    def test_recent_incoming_frames_keep_call_session_alive(self):
        engine = OwnerConversation(None, 123, "https://example.invalid", "secret")
        engine.active = True
        engine.started_at = 1000
        engine.last_frame_at = 1090
        self.assertFalse(engine.is_stale(now=1100))


if __name__ == "__main__":
    unittest.main()
