"""Regression test for the path verified on real hardware on 2026-12-29.

Microphone button press -> 接続中… -> ready -> speaking/通話中 ->
VoiceCall(on_event=bridge.on_event) -> TranscriptDelta/TranscriptDone
-> Faceboard overlay caption, with the icon-only microphone button
turned into a × button during the call and re-armed afterwards (idle/待機中).
All speech text here is dummy data; no Muse call is made.
"""
import asyncio
import json
import unittest
from dataclasses import make_dataclass

from faceboard_muse.bridge import Bridge
from faceboard_muse.cli import ResponseStarted, TranscriptDelta, TranscriptDone
from faceboard_muse.persistent import ButtonDetector, OverlayClient, listen

ResponseDone = make_dataclass('ResponseDone', ['response_id', 'status'])


class FakeOverlayClient(OverlayClient):
    """OverlayClient with the HTTP layer replaced by an event log."""

    def __init__(self):
        super().__init__()
        self.events = []
        # Stale registrations from ad-hoc local scripts: keeping
        # these next to the current button showed two microphones.
        self.buttons = [
            {'id': 'mic', 'label': 'mic', 'icon': 'microphone',
             'enabled': True},
            {'id': 'old', 'label': 'マイク', 'icon': 'microphone',
             'enabled': True},
        ]
        self.caption = None
        self.presses = [True]

    def request(self, method, path, payload=None):
        if method == 'GET' and path == '/overlay':
            return 200, json.dumps({'buttons': self.buttons}).encode()
        if method == 'GET' and path.startswith('/overlay/wait'):
            pressed = self.presses.pop(0) if self.presses else False
            self.events.append(('wait_press', pressed))
            return 200, json.dumps(
                {'id': 'microphone'} if pressed else {'reason': 'timeout'}
            ).encode()
        if method == 'GET' and path == '/state':
            return 200, json.dumps(
                {'screen': {'id': 'screen-1'}}).encode()
        if method == 'POST' and path == '/status':
            # Mirror real Faceboard: only id/face/caption are
            # accepted; anything else (e.g. buttons) is HTTP 400,
            # and normal answer buttons are never cleared here.
            if not set(payload) <= {'id', 'face', 'caption'}:
                return 400, b'{}'
            self.events.append(
                ('status', payload['face']['state'], payload['caption']))
            self.events.append(('status_keys', tuple(sorted(payload))))
            return 200, b'{}'
        if method == 'POST' and path == '/overlay':
            if 'buttons' in payload:
                self.buttons = payload['buttons']
                mic = [b for b in self.buttons if b['id'] == 'microphone']
                if mic:
                    # Icon-only (🎤) button: Faceboard #25 draws the
                    # icon and keeps the label as accessible name only.
                    self.events.append(('mic_icon', mic[0].get('icon')))
                    self.events.append(('mic_label', mic[0].get('label')))
                self.events.append(
                    ('mic', mic[0]['enabled'] if mic else None))
            if 'caption' in payload:
                self.caption = payload['caption']
                self.events.append(('caption', self.caption))
            return 200, b'{}'
        raise AssertionError(f'unexpected request {method} {path}')


class TestCaptionPath(unittest.IsolatedAsyncioTestCase):
    async def test_mic_press_to_caption_and_rearm(self):
        client = FakeOverlayClient()
        bridge = Bridge(client)
        detector = ButtonDetector()
        calls = []

        class Audio:
            def frames(self):
                return None

        class Listener:
            """Admission listener driven by the button detector."""

            def __init__(self, frames, actual_detector, realtime=True):
                self.preroll_bytes = 0

            async def wait(self):
                detector.reset()
                if calls:
                    # Second generation: let the button loop re-register
                    # the microphone, then end the persistent session.
                    await asyncio.sleep(0.05)
                    return False
                while not detector.feed(b'fake-pcm'):
                    await asyncio.sleep(0.001)
                return True

            async def aclose(self):
                pass

        class FakeVoiceCall:
            """Stands in for the SDK VoiceCall and its on_event callback."""

            def __init__(self, on_event):
                self.on_event = on_event

            async def run(self):
                self.on_event(ResponseStarted('response-1'))
                self.on_event(TranscriptDelta('response-1', 'テスト'))
                await asyncio.sleep(0.02)
                self.on_event(TranscriptDone('response-1', 'テスト発話です。'))
                self.on_event(ResponseDone('response-1', 'completed'))
                await asyncio.sleep(0.02)

        async def invoke(source, manual=False, on_ready=None):
            self.assertTrue(manual)
            if on_ready is not None:
                await on_ready()
            call = FakeVoiceCall(on_event=bridge.on_event)
            self.assertEqual(call.on_event, bridge.on_event)
            calls.append(call)
            await call.run()

        worker = asyncio.create_task(bridge.run())
        try:
            await listen(bridge, Audio(), detector, Listener, invoke)
        finally:
            bridge.close()
            await worker

        self.assertEqual(len(calls), 1)
        captions = [event[1] for event in client.events
                    if event[0] == 'caption' and event[1]]
        self.assertIn('テスト', captions)
        self.assertIn('テスト発話です。', captions)
        # Order: mic armed, pressed, × button for the call, caption
        # published, mic re-armed for the next press, removed at shutdown.
        mic_states = [event[1] for event in client.events
                      if event[0] == 'mic']
        self.assertEqual(mic_states[0], True)
        self.assertIn(('mic_label', '×'), client.events)
        cross = client.events.index(('mic_label', '×'))
        self.assertLess(cross,
                        len(client.events) - 1 -
                        client.events[::-1].index(('mic_label', 'マイク')))
        self.assertEqual(mic_states[-1], None)
        first_caption = next(
            i for i, event in enumerate(client.events)
            if event == ('caption', 'テスト発話です。'))
        self.assertLess(cross, first_caption)
        self.assertIsNone(client.caption)
        # Icon-only microphone, speaking/通話中 during the call (before
        # the transcript), idle/待機中 after it.
        self.assertIn(('mic_icon', 'microphone'), client.events)
        # Exactly one microphone button remains: the legacy 'mic'
        # and icon duplicates were removed on registration, and the
        # button itself is removed at shutdown.
        self.assertEqual(client.buttons, [])
        statuses = [event for event in client.events
                    if event[0] == 'status']
        # 接続中… right after the press, 通話中 only after ready.
        self.assertEqual(statuses, [('status', 'idle', '待機中'),
                                    ('status', 'speaking', '接続中…'),
                                    ('status', 'speaking', '通話中'),
                                    ('status', 'idle', '待機中'),
                                    ('status', 'idle', '待機中')])
        self.assertTrue(all('buttons' not in event[1]
                            for event in client.events
                            if event[0] == 'status_keys'))
        speaking = client.events.index(('status', 'speaking', '通話中'))
        self.assertLess(speaking, first_caption)


if __name__ == '__main__':
    unittest.main()
