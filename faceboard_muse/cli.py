"""Command line entry point."""
import argparse
import asyncio
from dataclasses import make_dataclass
from .bridge import Bridge, FaceboardClient

# The demo has the same public event fields as the SDK.
ResponseStarted = make_dataclass('ResponseStarted', ['response_id'])
TranscriptDelta = make_dataclass('TranscriptDelta', ['response_id', 'text'])
TranscriptDone = make_dataclass('TranscriptDone', ['response_id', 'text'])


async def demo(bridge):
    bridge.on_event(ResponseStarted('demo'))
    bridge.on_event(TranscriptDelta('demo', 'こんにちは'))
    bridge.on_event(TranscriptDone('demo', 'こんにちは、Faceboardです。'))


async def run(args):
    bridge = Bridge(FaceboardClient(args.port))
    worker = asyncio.create_task(bridge.run())
    try:
        if args.demo:
            await demo(bridge)
        else:
            from .live import live
            await live(bridge, args.vm_id)
    finally:
        bridge.close(clear=not args.demo)
        await worker


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', default=2525, type=int)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--demo', action='store_true', help='Use demo text. No Muse call.')
    mode.add_argument('--vm-id', help='Start a live call with this paired Muse VM.')
    args = parser.parse_args(argv)
    try:
        asyncio.run(run(args))
    except KeyboardInterrupt:
        return 130
    except (ImportError, OSError, RuntimeError, ValueError) as exc:
        parser.exit(1, f'Faceboard Muse failed: {type(exc).__name__}\n')
    return 0
