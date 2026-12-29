"""Run the actual overlay coordinator with test audio; no Muse calls."""
import asyncio
import sys
from faceboard_muse.bridge import Bridge
from faceboard_muse.cli import ResponseStarted, TranscriptDone
from faceboard_muse.persistent import OverlayClient, ButtonDetector, listen


async def main():
    bridge = Bridge(OverlayClient(int(sys.argv[1])))
    detector = ButtonDetector()
    calls = 0
    class Audio:
        def frames(self):
            return None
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
    async def invoke(source):
        nonlocal calls
        calls += 1
        bridge.on_event(ResponseStarted(str(calls)))
        bridge.on_event(TranscriptDone(str(calls), f'テスト発話 {calls}'))
        # Keep the call open until the test sees the new caption after a board change.
        for _ in range(100):
            await asyncio.sleep(.05)
            screen = bridge.client.screen()
            if screen == f'finish-{calls}':
                return
        raise RuntimeError('Test did not finish call')
    worker = asyncio.create_task(bridge.run())
    try:
        await listen(bridge, Audio(), detector, Listener, invoke)
    finally:
        bridge.close()
        await worker


if __name__ == '__main__':
    asyncio.run(main())
