"""Persistent local microphone control for Faceboard."""
import asyncio
import http.client
import json
import logging

from .bridge import FaceboardClient, FaceboardError
from .live import LiveUnavailable, log_timing

NETWORK_ERRORS = (OSError, http.client.HTTPException, FaceboardError)
# How long おやすみなさい stays up after the × button ends a call.
END_CAPTION_S = 1.5
# The × button starts disabled and is enabled after this delay:
# the press that started the call must not land on the × button
# that replaces the microphone under the same finger/cursor.
CROSS_ENABLE_DELAY_S = 0.8


class OverlayClient(FaceboardClient):
    """The overlay does not depend on the active screen ID.

    The microphone is managed by the connected local relay
    (faceboard_muse.relay); this client only reports call state
    and receives presses. Without a relay it falls back to the
    overlay registration for older faceboard versions.
    """

    def __init__(self, port=2525, relay=None):
        super().__init__(port)
        self.relay = relay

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

    def set_status(self, state, caption):
        """Show the face state and caption on the active screen.

        The overlay caption carries the live transcript; the screen
        status carries speaking/通話中 during a call and idle/待機中
        afterwards, so the display does not fall back to waiting
        while a call is in progress.
        """
        screen_id = self.screen()
        # Faceboard accepts only id/face/caption here and rejects
        # anything else (HTTP 400), so never send buttons: the
        # screen's normal answer buttons must stay untouched.
        payload = {'id': screen_id, 'face': {'state': state},
                   'caption': caption}
        status, _ = self.request('POST', '/status', payload)
        if status in (400, 409):
            next_id = self.screen()
            if next_id != screen_id:
                payload['id'] = next_id
                status, _ = self.request('POST', '/status', payload)
        if not 200 <= status < 300:
            raise FaceboardError('Status rejected')

    def reset_overlay(self):
        self.patch({'caption': None, 'avatar': None})

    def set_mic(self, enabled, calling=False):
        if self.relay is not None:
            if enabled is None:
                self.relay.mic_state('waiting')
            elif calling:
                self.relay.mic_state('calling')
            else:
                self.relay.mic_state('waiting')
            # Compatibility: older faceboard shows this overlay
            # registration; current faceboard strips it and manages
            # the button through the relay. Ordinary buttons stay.
            buttons = [button for button in self.overlay()
                       if button['id'] not in ('microphone', 'mic')
                       and button.get('icon') != 'microphone']
            if enabled is not None:
                if calling:
                    buttons.append({'id': 'microphone', 'label': '×',
                                    'enabled': enabled})
                else:
                    buttons.append({'id': 'microphone', 'label': 'マイク',
                                    'icon': 'microphone',
                                    'enabled': enabled})
            self.patch({'buttons': buttons})
            return
        # Drop every earlier microphone registration, not just the
        # current id: ad-hoc local scripts used id 'mic' (and other
        # ids) with the same icon, and keeping those next to the
        # 'microphone' button showed two microphone buttons. This
        # goes through the overlay API only; it never touches the
        # screen's normal answer buttons. If a legacy script keeps
        # re-registering, stop that script itself (see README).
        buttons = [button for button in self.overlay()
                   if button['id'] not in ('microphone', 'mic')
                   and button.get('icon') != 'microphone']
        if enabled is not None:
            if calling:
                # During a call (including 接続中…) the same place
                # becomes a × button: pressing it is the opposite
                # of the wake word, ending the call with
                # おやすみなさい. The label is shown as text, so
                # no icon key: current Faceboard only knows the
                # microphone icon and rejects unknown icons.
                buttons.append({'id': 'microphone', 'label': '×',
                                'enabled': enabled})
            else:
                # Faceboard #25 renders icon:'microphone' as an
                # icon-only (🎤) button; the label is only the
                # accessible name and is not shown as text.
                buttons.append({'id': 'microphone', 'label': 'マイク',
                                'icon': 'microphone', 'enabled': enabled})
        self.patch({'buttons': buttons})

    def has_mic(self):
        if self.relay is not None:
            return self.relay.status()['connected']
        return any(button['id'] == 'microphone' for button in self.overlay())

    def wait_press(self):
        if self.relay is not None and \
                self.relay.wait_mic(timeout=0) is not None:
            return True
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


async def button_loop(client, detector, stop, retry_delay=.25, presses=None):
    """Register on each idle generation; poll only while waiting for activation."""
    registered = False
    while not stop.is_set():
        try:
            if not registered:
                await asyncio.to_thread(client.reset_overlay)
                await asyncio.to_thread(client.set_mic, True)
                # Waiting again: idle/待機中, so a stale speaking
                # display from an earlier call does not stay up.
                await show_status(client, 'idle', '待機中')
                registered = True
            if presses is not None:
                try:
                    pressed = await asyncio.wait_for(presses.get(), .05)
                except TimeoutError:
                    pressed = False
            else:
                pressed = await asyncio.to_thread(client.wait_press)
            if stop.is_set():
                return
            if pressed:
                log_timing('press', True)
                detector.pressed = True
                return
            if not await asyncio.to_thread(client.has_mic):
                registered = False
        except NETWORK_ERRORS:
            registered = False
            await asyncio.sleep(retry_delay)


async def set_mic(client, enabled, calling=False):
    try:
        if calling:
            await asyncio.to_thread(client.set_mic, enabled, True)
        else:
            await asyncio.to_thread(client.set_mic, enabled)
    except NETWORK_ERRORS:
        return False
    return True


async def show_status(client, state, caption):
    try:
        await asyncio.to_thread(client.set_status, state, caption)
    except NETWORK_ERRORS:
        return False
    return True


async def press_loop(client, presses, retry_delay=.25):
    """The single overlay-press waiter for the whole session.

    A cancelled wait_press thread stays registered as a waiter on
    the Faceboard side for up to its 1 second timeout and would
    steal the next press (the microphone stayed disabled and no
    call started). One long-lived waiter routing presses through
    a queue avoids that: button_loop and end_loop only consume.
    """
    while True:
        try:
            if await asyncio.to_thread(client.wait_press):
                presses.put_nowait(True)
        except NETWORK_ERRORS:
            await asyncio.sleep(retry_delay)


async def end_loop(client, retry_delay=.25, presses=None):
    """Wait for the × button while a call (or its startup) runs.

    Registering the × button clears any undelivered earlier press
    on the Faceboard side, so this only sees a fresh × press.
    """
    if presses is not None:
        await presses.get()
        log_timing('end_press', True)
        return True
    while True:
        try:
            if await asyncio.to_thread(client.wait_press):
                log_timing('end_press', True)
                return True
        except NETWORK_ERRORS:
            await asyncio.sleep(retry_delay)


async def enable_cross(client):
    await asyncio.sleep(CROSS_ENABLE_DELAY_S)
    await set_mic(client, True, calling=True)


async def listen(bridge, audio, detector, listener_type, invoke):
    """One microphone, one admission listener, one call at a time."""
    client = bridge.client
    presses = asyncio.Queue()
    pressing = asyncio.create_task(press_loop(client, presses))
    try:
        while True:
            listener = listener_type(audio.frames(), detector, realtime=True)
            stop = asyncio.Event()
            # Let SDK reset the detector before the button loop can admit input.
            waiting = asyncio.create_task(listener.wait())
            buttons = asyncio.create_task(button_loop(client, detector, stop, presses=presses))
            try:
                try:
                    detected = await waiting
                finally:
                    stop.set()
                    await buttons
                if not detected:
                    return
                manual = bool(detector.pressed)
                log_timing('detect', manual)
                # Same place, now a × button (also while 接続中…,
                # so startup can be cancelled the same way). It
                # starts disabled; enable_cross turns it on after a
                # short delay so the starting press cannot land on
                # it as the finger/cursor lifts.
                await set_mic(client, False, calling=True)
                # The VM lookup and Noise transport take time after a
                # press, so show 接続中… first and switch to
                # speaking/通話中 only once the transport is ready.
                # State goes through POST /status only; the overlay
                # caption is the transcript alone, so a state update
                # never replaces or clears the subtitle.
                await show_status(client, 'speaking', '接続中…')

                async def on_ready():
                    await show_status(client, 'speaking', '通話中')

                ended = False
                call = asyncio.create_task(
                    invoke(listener, manual=manual, on_ready=on_ready))
                ending = asyncio.create_task(end_loop(client, presses=presses))
                enabling = asyncio.create_task(enable_cross(client))
                try:
                    done, _ = await asyncio.wait(
                        {call, ending}, return_when=asyncio.FIRST_COMPLETED)
                    if ending in done:
                        ended = True
                        call.cancel()
                    await call
                except asyncio.CancelledError:
                    if not ended:
                        call.cancel()
                        raise
                except LiveUnavailable:
                    # No call began. Do not expose SDK errors or pairing values.
                    logging.warning(
                        'Muse call did not start. Check the existing pairing, '
                        'MUSEGADGET_STATE_DIR, VM selection and network. '
                        'Press the microphone to retry.'
                    )
                except (OSError, http.client.HTTPException):
                    # A failed connection can be retried by a new explicit activation.
                    logging.warning('Muse connection failed. Press the microphone to retry.')
                finally:
                    ending.cancel()
                    enabling.cancel()
                    await asyncio.gather(ending, enabling,
                                         return_exceptions=True)
                    bridge.active = False
                    if ended:
                        bridge.update('おやすみなさい')
                        await show_status(client, 'idle', 'おやすみなさい')
                        await asyncio.sleep(END_CAPTION_S)
                    else:
                        bridge.update('')
                    await show_status(client, 'idle', '待機中')
            finally:
                await listener.aclose()
    finally:
        pressing.cancel()
        await asyncio.gather(pressing, return_exceptions=True)
        await set_mic(client, None)
        try:
            await asyncio.to_thread(client.reset_overlay)
        except NETWORK_ERRORS:
            pass
