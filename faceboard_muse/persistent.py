"""Persistent local microphone control for Faceboard."""
import asyncio
import http.client
import json

from .bridge import FaceboardClient, FaceboardError

NETWORK_ERRORS = (OSError, http.client.HTTPException, FaceboardError)


class OverlayClient(FaceboardClient):
    """The overlay does not depend on the active screen ID."""

    def overlay(self):
        status, body = self.request('GET', '/overlay')
        if status != 200:
            raise FaceboardError('Overlay unavailable')
        try:
            buttons = json.loads(body)['buttons']
            if not isinstance(buttons, list):
                raise ValueError()
            if any(not isinstance(button, dict) or 'id' not in button for button in buttons):
                raise ValueError()
        except (ValueError, TypeError, KeyError) as exc:
            raise FaceboardError('Invalid overlay') from exc
        return buttons

    def patch(self, values):
        status, _ = self.request('POST', '/overlay', values)
        if not 200 <= status < 300:
            raise FaceboardError('Overlay update rejected')

    def set_caption(self, text):
        self.patch({'caption': text or None})

    def reset_overlay(self):
        self.patch({'caption': None, 'avatar': None})

    def set_mic(self, enabled):
        buttons = [button for button in self.overlay() if button['id'] != 'microphone']
        if enabled is not None:
            buttons.append({'id': 'microphone', 'label': 'マイク',
                            'icon': 'microphone', 'enabled': enabled})
        self.patch({'buttons': buttons})

    def has_mic(self):
        return any(button['id'] == 'microphone' for button in self.overlay())

    def wait_press(self):
        status, body = self.request('GET', '/overlay/wait?timeout=1')
        if status != 200:
            raise FaceboardError('Overlay wait failed')
        try:
            return json.loads(body).get('id') == 'microphone'
        except (AttributeError, ValueError) as exc:
            raise FaceboardError('Invalid wait result') from exc


class Passthrough:
    def feed(self, pcm):
        return pcm


class ButtonDetector:
    """Adapt the official detector interface to accept a manual activation."""

    def __init__(self, detector=None):
        self.detector = detector
        self.pressed = False

    def reset(self):
        self.pressed = False
        if self.detector is not None:
            self.detector.reset()

    def feed(self, pcm):
        if self.pressed:
            return True
        return self.detector is not None and self.detector.feed(pcm)

    def resampler(self):
        if self.detector is None:
            return Passthrough()
        from musegadget.wakeword_input import Pcm24To16
        native = getattr(self.detector, 'resampler', None)
        return native() if callable(native) else Pcm24To16()


async def button_loop(client, detector, stop, retry_delay=.25):
    """Register on each idle generation; poll only while waiting for activation."""
    registered = False
    while not stop.is_set():
        try:
            if not registered:
                await asyncio.to_thread(client.reset_overlay)
                await asyncio.to_thread(client.set_mic, True)
                registered = True
            pressed = await asyncio.to_thread(client.wait_press)
            if stop.is_set():
                return
            if pressed:
                detector.pressed = True
                return
            if not await asyncio.to_thread(client.has_mic):
                registered = False
        except NETWORK_ERRORS:
            registered = False
            await asyncio.sleep(retry_delay)


async def set_mic(client, enabled):
    try:
        await asyncio.to_thread(client.set_mic, enabled)
    except NETWORK_ERRORS:
        return False
    return True


async def listen(bridge, audio, detector, listener_type, invoke):
    """One microphone, one admission listener, one call at a time."""
    client = bridge.client
    try:
        while True:
            listener = listener_type(audio.frames(), detector, realtime=True)
            stop = asyncio.Event()
            # Let SDK reset the detector before the button loop can admit input.
            waiting = asyncio.create_task(listener.wait())
            buttons = asyncio.create_task(button_loop(client, detector, stop))
            try:
                try:
                    detected = await waiting
                finally:
                    stop.set()
                    await buttons
                if not detected:
                    return
                await set_mic(client, False)
                try:
                    await invoke(listener)
                except (OSError, http.client.HTTPException):
                    # A failed connection can be retried by a new explicit activation.
                    pass
                finally:
                    bridge.active = False
                    bridge.update('')
            finally:
                await listener.aclose()
    finally:
        await set_mic(client, None)
        try:
            await asyncio.to_thread(client.reset_overlay)
        except NETWORK_ERRORS:
            pass
