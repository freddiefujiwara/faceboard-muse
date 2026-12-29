"""Run the actual overlay coordinator with test audio; no Muse calls."""
import asyncio
import sys
import json
from pathlib import Path
from faceboard_muse.avatar import AvatarBridge, PlaybackOutput
from faceboard_muse.cli import ResponseStarted, TranscriptDone
from faceboard_muse.persistent import OverlayClient, ButtonDetector, listen


async def main():
    board = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
    bridge = AvatarBridge(OverlayClient(int(sys.argv[1])), board)
    detector = ButtonDetector()
    calls = 0
    class Audio:
        output_latency = .2
        def frames(self):
            return None
        def write(self, pcm):
            return len(pcm)
    class Listener:
        def __init__(self, *args, **kwargs):
            pass
        async def wait(self):
            detector.reset()
            if calls >= 2:
                return False
            while not detector.feed(b'fake'):
                await asyncio.sleep(.01)
            return True
        async def aclose(self):
            pass
    audio = Audio()
    output = PlaybackOutput(audio, bridge)
    async def invoke(source, manual=False, on_ready=None):
        nonlocal calls
        calls += 1
        if on_ready is not None:
            await on_ready()
        bridge.on_event(ResponseStarted(str(calls)))
        bridge.on_event(TranscriptDone(str(calls), f'テスト発話 {calls}'))
        # Keep the call open until the test sees the new caption after a board change.
        for _ in range(100):
            output.write(b"\xff\x01" * 960)
            await asyncio.sleep(.05)
            screen = bridge.client.screen()
            if screen == f'finish-{calls}':
                output.finish()
                return
        raise RuntimeError('Test did not finish call')
    worker = asyncio.create_task(bridge.run())
    try:
        await listen(bridge, audio, detector, Listener, invoke)
    finally:
        bridge.close()
        await worker


if __name__ == '__main__':
    asyncio.run(main())
