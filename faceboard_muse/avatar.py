"""Show a UI-supplied avatar while audible PCM is queued for playback."""
import asyncio
import struct

from .bridge import Bridge, latest_phrase


class AvatarBridge(Bridge):
    def __init__(self, client, board):
        super().__init__(client)
        self.board = board
        self.speaking = False

    def set_speaking(self, speaking):
        if self.speaking != speaking:
            self.speaking = speaking
            self.changed.set()

    def publication(self):
        # One patch applies both fields without replacing the active board/buttons.
        return self.client.patch, ({
            'caption': latest_phrase(self.text) or None,
            'avatar': self.board if self.speaking else None
        },)

    def close(self, clear=True):
        self.set_speaking(False)
        super().close(clear)


class PlaybackOutput:
    """Keep the official output device and observe its accepted PCM writes."""

    def __init__(self, audio, bridge):
        self.audio = audio
        self.bridge = bridge
        self.timer = None

    def __getattr__(self, name):
        return getattr(self.audio, name)

    def write(self, pcm):
        pending = self.audio.write(pcm)
        # Use the SDK's audible PCM threshold (RMS 300).
        samples = len(pcm) // 2
        audible = samples and sum(x*x for (x,) in struct.iter_unpack('<h',pcm)) >= samples * 300**2
        if audible:
            if self.timer is not None:
                self.timer.cancel()
            self.bridge.set_speaking(True)
            seconds = pending / 48000 + self.audio.output_latency
            self.timer = asyncio.get_running_loop().call_later(seconds,self.finish)
        return pending

    def flush(self):
        self.finish()
        return self.audio.flush()

    def finish(self):
        if self.timer is not None:
            self.timer.cancel()
            self.timer = None
        self.bridge.set_speaking(False)


def output_for(bridge, audio):
    if isinstance(bridge, AvatarBridge):
        return PlaybackOutput(audio, bridge)
    return audio
