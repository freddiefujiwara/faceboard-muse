"""Command line entry point."""
import argparse
import asyncio
import json
import logging
import os
import signal
from pathlib import Path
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
    relay = None
    if args.persistent:
        from .persistent import OverlayClient
        from .relay import LocalRelay
        # Local relay: faceboard dials http://127.0.0.1:8787
        # (FACEBOARD_RELAY_PORT overrides). Only one local relay
        # (Muse or Gemini) should listen at a time.
        relay = LocalRelay(
            port=int(os.environ.get('FACEBOARD_RELAY_PORT', '8787')),
            token=os.environ.get('FACEBOARD_RELAY_TOKEN', ''))
        try:
            relay.listen()
            logging.info('muse-relay listening')
        except OSError:
            logging.info('muse-relay unavailable')
            relay = None
        client = OverlayClient(args.port, relay=relay)
        if args.avatar_board:
            from .avatar import AvatarBridge
            board = json.loads(Path(args.avatar_board).read_text(encoding='utf-8'))
            bridge = AvatarBridge(client, board)
        else:
            bridge = Bridge(client)
    else:
        bridge = Bridge(FaceboardClient(args.port))
    worker = asyncio.create_task(bridge.run())
    loop = asyncio.get_running_loop()
    signal_installed = False
    if args.persistent:
        try:
            loop.add_signal_handler(signal.SIGTERM, asyncio.current_task().cancel)
            signal_installed = True
        except NotImplementedError:
            pass  # Windows does not provide event-loop signal handlers.
    try:
        if args.demo:
            await demo(bridge)
        elif args.persistent:
            from .live import persistent_live
            await persistent_live(bridge, args.vm_id, args.wake_word)
        else:
            from .live import live
            await live(bridge, args.vm_id)
    finally:
        try:
            bridge.close(clear=not args.demo)
            await worker
            if relay is not None:
                relay.close()
        finally:
            if signal_installed:
                loop.remove_signal_handler(signal.SIGTERM)


def main(argv=None):
    # Timing lines (press/detect/ready/no_speech) go to stderr so
    # systemd captures them in the journal.
    logging.basicConfig(level=logging.INFO, format='%(message)s')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', default=2525, type=int)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--demo', action='store_true', help='Use demo text. No Muse call.')
    mode.add_argument('--vm-id', help='Start a live call with this paired Muse VM.')
    parser.add_argument('--persistent', action='store_true', help='Wait for the microphone button.')
    parser.add_argument('--avatar-board', help='Faceboard UI speaking avatar Board JSON file.')
    parser.add_argument('--wake-word', action='store_true', help='Also listen locally for Hey Muse.')
    args = parser.parse_args(argv)
    if args.avatar_board and not args.persistent:
        parser.error('--avatar-board needs --persistent')
    if args.wake_word and (not args.persistent or args.demo):
        parser.error('--wake-word needs --persistent and --vm-id')
    try:
        asyncio.run(run(args))
    except (KeyboardInterrupt, asyncio.CancelledError):
        return 130
    except (ImportError, OSError, RuntimeError, ValueError) as exc:
        parser.exit(1, f'Faceboard Muse failed: {type(exc).__name__}\n')
    return 0
