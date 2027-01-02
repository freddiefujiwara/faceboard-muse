import asyncio
import sys
import unittest
from unittest.mock import AsyncMock, Mock, patch

from faceboard_muse.bridge import FaceboardError
from faceboard_muse.live import LiveUnavailable
from faceboard_muse.persistent import OverlayClient, ButtonDetector, button_loop, end_loop, press_loop, set_mic, show_status, listen


def arm_press(bridge):
    """Press the mic once per idle registration; never press ×."""
    import time
    state={'armed':False}
    def wait():
        time.sleep(0.01)
        if state['armed']:
            state['armed']=False
            return True
        return False
    def set_mic(*args):
        if args==(True,):
            state['armed']=True
    bridge.client.wait_press.side_effect=wait
    bridge.client.set_mic.side_effect=set_mic


class TestOverlay(unittest.TestCase):
    def setUp(self):
        self.client = OverlayClient()

    def test_overlay(self):
        cases = [(500, b''), (200,b'bad'), (200,b'{}'), (200,b'[]'),
                 (200,b'{"buttons":{}}'), (200,b'{"buttons":[42]}'),
                 (200,b'{"buttons":[{}]}')]
        for result in cases:
            with self.subTest(result=result), patch.object(self.client,'request',return_value=result):
                with self.assertRaises(FaceboardError):
                    self.client.overlay()
        with patch.object(self.client,'request',return_value=(200,b'{"buttons":[{"id":"microphone"}]}')):
            self.assertTrue(self.client.has_mic())
        with patch.object(self.client,'request',return_value=(200,b'{"buttons":[{"id":"other"}]}')):
            self.assertFalse(self.client.has_mic())

    def test_patch(self):
        for status in (200,500):
            with patch.object(self.client,'request',return_value=(status,b'')) as request:
                if status==200:
                    self.client.set_caption('')
                    request.assert_called_with('POST','/overlay',{'caption':None})
                    self.client.set_caption('hi')
                    request.assert_called_with('POST','/overlay',{'caption':'hi'})
                    self.client.reset_overlay()
                    request.assert_called_with('POST','/overlay',{'caption':None,'avatar':None})
                else:
                    with self.assertRaises(FaceboardError):
                        self.client.set_caption('hi')

    def test_mic(self):
        other={'id':'other','label':'OK','enabled':True}
        # Legacy ad-hoc registrations (id 'mic', or any other id with
        # the microphone icon) must not survive next to the current
        # button: that showed two microphone buttons on the device.
        legacy=[{'id':'mic','label':'mic','icon':'microphone','enabled':True},
                {'id':'old','label':'マイク','icon':'microphone','enabled':True}]
        with patch.object(self.client,'overlay',return_value=[other,{'id':'microphone'}]+legacy),patch.object(self.client,'patch') as send:
            self.client.set_mic(True)
            send.assert_called_with({'buttons':[other,{'id':'microphone','label':'マイク','icon':'microphone','enabled':True}]})
            self.client.set_mic(None)
            send.assert_called_with({'buttons':[other]})
            # During a call the same place is a × button (text label,
            # no icon: Faceboard rejects unknown icons).
            self.client.set_mic(True, calling=True)
            send.assert_called_with({'buttons':[other,{'id':'microphone','label':'×','enabled':True}]})

    def test_status(self):
        # speaking/通話中 on the active screen, retry once if the
        # screen changed, reject otherwise.
        with patch.object(self.client,'screen',side_effect=['a']),patch.object(self.client,'request',return_value=(200,b'')) as request:
            self.client.set_status('speaking','通話中')
            # /status accepts only id/face/caption: sending buttons
            # is rejected with HTTP 400, and the screen's normal
            # answer buttons must never be cleared from here.
            request.assert_called_with('POST','/status',{'id':'a','face':{'state':'speaking'},'caption':'通話中'})
            self.assertNotIn('buttons',request.call_args.args[2])
        with patch.object(self.client,'screen',side_effect=['a','b']),patch.object(self.client,'request',side_effect=[(409,b''),(200,b'')]) as request:
            self.client.set_status('idle','待機中')
            self.assertEqual(request.call_args.args[2]['id'],'b')
        with patch.object(self.client,'screen',side_effect=['a','a']),patch.object(self.client,'request',return_value=(400,b'')):
            with self.assertRaises(FaceboardError):
                self.client.set_status('speaking','通話中')
        with patch.object(self.client,'screen',side_effect=['a']),patch.object(self.client,'request',return_value=(500,b'')):
            with self.assertRaises(FaceboardError):
                self.client.set_status('speaking','通話中')

    def test_wait(self):
        for status,body,expected in [
            (200,b'{"id":"microphone"}',True),(200,b'{"reason":"timeout"}',False),
            (200,b'{"id":"other"}',False),(200,b'bad',None),(200,b'[]',None),(403,b'',None)]:
            with self.subTest(body=body),patch.object(self.client,'request',return_value=(status,body)):
                if expected is None:
                    with self.assertRaises(FaceboardError):
                        self.client.wait_press()
                else:
                    self.assertEqual(self.client.wait_press(),expected)


class TestDetector(unittest.TestCase):
    def test_manual(self):
        d=ButtonDetector()
        d.reset()
        self.assertFalse(d.feed(b'abc'))
        self.assertEqual(d.resampler().feed(b'x'),b'x')
        d.pressed=True
        self.assertTrue(d.feed(b'x'))

    def test_wake(self):
        real=Mock()
        real.feed.return_value=True
        d=ButtonDetector(real)
        d.reset()
        real.reset.assert_called_once()
        self.assertTrue(d.feed(b'x'))
        fallback=Mock()
        sdk=Mock(Pcm24To16=fallback)
        with patch.dict(sys.modules,{'musegadget.wakeword_input':sdk}):
            self.assertIs(d.resampler(),real.resampler.return_value)
            real.resampler=None
            self.assertIs(d.resampler(),fallback.return_value)


class TestAsync(unittest.IsolatedAsyncioTestCase):
    async def test_button_retry(self):
        client=Mock()
        stop=asyncio.Event()
        detector=ButtonDetector()
        client.wait_press.side_effect=[OSError(),False,False,True]
        client.has_mic.side_effect=[True,False]
        await button_loop(client,detector,stop,0)
        self.assertTrue(detector.pressed)
        self.assertEqual(client.set_mic.call_count,3)
        self.assertEqual(client.reset_overlay.call_count,3)

    async def test_stopped(self):
        client=Mock()
        stop=asyncio.Event()
        detector=ButtonDetector()
        def wait():
            stop.set()
            return True
        client.wait_press.side_effect=wait
        await button_loop(client,detector,stop,0)
        self.assertFalse(detector.pressed)
        await button_loop(client,detector,stop,0)
        self.assertEqual(client.wait_press.call_count,1)

    async def test_set(self):
        client=Mock()
        self.assertTrue(await set_mic(client,True))
        self.assertTrue(await set_mic(client,True,calling=True))
        client.set_mic.assert_called_with(True,True)
        client.set_mic.side_effect=OSError()
        self.assertFalse(await set_mic(client,None))
        self.assertTrue(await show_status(client,'speaking','通話中'))
        client.set_status.assert_called_with('speaking','通話中')
        client.set_status.side_effect=OSError()
        self.assertFalse(await show_status(client,'idle','待機中'))

    async def test_listen(self):
        bridge=Mock()
        arm_press(bridge)
        audio=Mock()
        async def detected():
            await asyncio.sleep(0.05)
            return True
        listeners=[Mock(wait=AsyncMock(side_effect=detected),aclose=AsyncMock()) for _ in range(2)]
        listeners.append(Mock(wait=AsyncMock(return_value=False),aclose=AsyncMock()))
        invoke=AsyncMock(side_effect=[OSError(),None])
        await listen(bridge,audio,ButtonDetector(),Mock(side_effect=listeners),invoke)
        self.assertEqual(invoke.await_count,2)
        for listener in listeners:
            listener.aclose.assert_awaited_once()
        self.assertFalse(bridge.active)
        # State (接続中…/通話中) never goes through the caption:
        # bridge.update is only the end-of-call clear.
        self.assertEqual([c.args for c in bridge.update.call_args_list],
                         [('',),('',)])
        self.assertEqual([c.kwargs['manual'] for c in invoke.await_args_list],
                         [True,True])
        # idle/待機中 while waiting (registration), 接続中… after the
        # press, back to idle/待機中 afterwards.
        self.assertEqual([c.args for c in bridge.client.set_status.call_args_list],
                         [('idle','待機中'),('speaking','接続中…'),('idle','待機中'),
                          ('idle','待機中'),('speaking','接続中…'),('idle','待機中'),
                          ('idle','待機中')])
        self.assertEqual(bridge.client.set_mic.call_args.args,(None,))

    async def test_ready_switches_connecting_to_in_call_and_logs_timing(self):
        bridge=Mock()
        arm_press(bridge)
        async def detected():
            await asyncio.sleep(0.05)
            return True
        listeners=[Mock(wait=AsyncMock(side_effect=detected),aclose=AsyncMock()),
                   Mock(wait=AsyncMock(return_value=False),aclose=AsyncMock())]
        async def invoke(listener, manual=False, on_ready=None):
            self.assertTrue(manual)
            await on_ready()
        with self.assertLogs(level='INFO') as logs:
            await listen(bridge,Mock(),ButtonDetector(),Mock(side_effect=listeners),invoke)
        # Status updates do not touch the caption at all.
        self.assertEqual([c.args for c in bridge.update.call_args_list],
                         [('',)])
        self.assertEqual([c.args for c in bridge.client.set_status.call_args_list],
                         [('idle','待機中'),('speaking','接続中…'),
                          ('speaking','通話中'),('idle','待機中'),('idle','待機中')])
        timing=[line for line in logs.output if 'timing event=' in line]
        self.assertTrue(any('event=press' in line for line in timing))
        self.assertTrue(any('event=detect' in line and 'manual=True' in line
                            for line in timing))

    async def test_unavailable_call_rearms_without_leaking(self):
        bridge = Mock()
        arm_press(bridge)
        listeners = [Mock(wait=AsyncMock(return_value=True), aclose=AsyncMock())
                     for _ in range(2)]
        listeners.append(Mock(wait=AsyncMock(return_value=False), aclose=AsyncMock()))
        invoke = AsyncMock(side_effect=[LiveUnavailable('private-exception-value'), None])
        with self.assertLogs(level='WARNING') as logs:
            await listen(bridge, Mock(), ButtonDetector(), Mock(side_effect=listeners), invoke)
        self.assertEqual(invoke.await_count, 2)
        self.assertEqual([c.args for c in bridge.client.set_mic.call_args_list],
                         [(True,), (False, True), (True,), (False, True), (True,), (None,)])
        self.assertIn('MUSEGADGET_STATE_DIR', logs.output[0])
        self.assertNotIn('private-exception-value', logs.output[0])

    async def test_fatal_runtime_error_is_not_hidden(self):
        bridge = Mock()
        arm_press(bridge)
        listener = Mock(wait=AsyncMock(return_value=True), aclose=AsyncMock())
        invoke = AsyncMock(side_effect=RuntimeError('fatal cleanup'))
        with self.assertRaises(RuntimeError):
            await listen(bridge, Mock(), ButtonDetector(), Mock(return_value=listener), invoke)
        self.assertEqual(invoke.await_count, 1)
        self.assertEqual(bridge.client.set_mic.call_args.args, (None,))
        listener.aclose.assert_awaited_once()

    async def test_cancel_cleanup(self):
        bridge=Mock()
        listener=Mock(wait=AsyncMock(side_effect=asyncio.CancelledError()),aclose=AsyncMock())
        bridge.client.wait_press.return_value=False
        with self.assertRaises(asyncio.CancelledError):
            await listen(bridge,Mock(),ButtonDetector(),Mock(return_value=listener),AsyncMock())
        listener.aclose.assert_awaited_once()
        self.assertEqual(bridge.client.set_mic.call_args.args,(None,))

    async def test_simultaneous_triggers_and_rearm(self):
        bridge=Mock()
        audio=Mock()
        detector=ButtonDetector(Mock(feed=Mock(return_value=True)))
        arm_press(bridge)
        calls=[]
        active=0
        class Listener:
            def __init__(self,*args,**kwargs):
                self.preroll_bytes=100
            async def wait(self):
                detector.reset()
                if len(calls)==2:
                    return False
                # A real detector may trigger on the same turn as the HTTP action.
                for _ in range(10):
                    await asyncio.sleep(0.001)
                    if detector.pressed:
                        break
                return detector.feed(b'pcm')
            async def aclose(self):
                self.closed=True
        async def call(listener, manual=False, on_ready=None):
            self.assertTrue(manual)
            await on_ready()
            nonlocal active
            active += 1
            self.assertEqual(active,1)
            calls.append(listener)
            await asyncio.sleep(.001)
            active -= 1
        await listen(bridge,audio,detector,Listener,call)
        self.assertEqual(len(calls),2)
        self.assertTrue(all(listener.closed for listener in calls))
        self.assertEqual(active,0)

    async def test_end_loop_retry(self):
        client=Mock()
        client.wait_press.side_effect=[OSError(),False,True]
        with self.assertLogs(level='INFO') as logs:
            self.assertTrue(await end_loop(client,0))
        self.assertTrue(any('event=end_press' in line for line in logs.output))

    async def test_press_loop_and_queue_consumers(self):
        client=Mock()
        client.wait_press.side_effect=[OSError(),True]
        presses=asyncio.Queue()
        task=asyncio.create_task(press_loop(client,presses,0))
        self.assertTrue(await asyncio.wait_for(presses.get(),1))
        task.cancel()
        await asyncio.gather(task,return_exceptions=True)
        # button_loop and end_loop consume from the queue.
        detector=ButtonDetector()
        presses.put_nowait(True)
        await button_loop(client,detector,asyncio.Event(),0,presses=presses)
        self.assertTrue(detector.pressed)
        presses.put_nowait(True)
        with self.assertLogs(level='INFO'):
            self.assertTrue(await end_loop(client,presses=presses))

    async def test_cross_button_ends_call_with_goodnight(self):
        bridge=Mock()
        # First press starts the call, second press is the × button.
        presses=iter([True,True])
        def wait():
            import time
            time.sleep(0.01)
            return next(presses,False)
        bridge.client.wait_press.side_effect=wait
        listeners=[Mock(wait=AsyncMock(return_value=True),aclose=AsyncMock()),
                   Mock(wait=AsyncMock(return_value=False),aclose=AsyncMock())]
        started=asyncio.Event()
        async def invoke(listener, manual=False, on_ready=None):
            await on_ready()
            started.set()
            await asyncio.sleep(10)
        with patch('faceboard_muse.persistent.END_CAPTION_S',0):
            await listen(bridge,Mock(),ButtonDetector(),Mock(side_effect=listeners),invoke)
        self.assertTrue(started.is_set())
        self.assertEqual([c.args for c in bridge.client.set_mic.call_args_list],
                         [(True,),(False,True),(True,),(None,)])
        self.assertEqual([c.args for c in bridge.update.call_args_list],
                         [('おやすみなさい',)])
        self.assertEqual([c.args for c in bridge.client.set_status.call_args_list],
                         [('idle','待機中'),('speaking','接続中…'),
                          ('speaking','通話中'),('idle','おやすみなさい'),
                          ('idle','待機中'),('idle','待機中')])

    async def test_cross_button_enabled_after_delay(self):
        bridge=Mock()
        arm_press(bridge)
        listeners=[Mock(wait=AsyncMock(return_value=True),aclose=AsyncMock()),
                   Mock(wait=AsyncMock(return_value=False),aclose=AsyncMock())]
        async def invoke(listener, manual=False, on_ready=None):
            await on_ready()
            await asyncio.sleep(0.2)
        with patch('faceboard_muse.persistent.CROSS_ENABLE_DELAY_S',0.05):
            await listen(bridge,Mock(),ButtonDetector(),Mock(side_effect=listeners),invoke)
        self.assertEqual([c.args for c in bridge.client.set_mic.call_args_list],
                         [(True,),(False,True),(True,True),(True,),(None,)])

    async def test_external_cancel_during_call(self):
        bridge=Mock()
        arm_press(bridge)
        listener=Mock(wait=AsyncMock(return_value=True),aclose=AsyncMock())
        async def invoke(listener, manual=False, on_ready=None):
            await asyncio.sleep(10)
        task=asyncio.create_task(
            listen(bridge,Mock(),ButtonDetector(),Mock(return_value=listener),invoke))
        await asyncio.sleep(0.1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        listener.aclose.assert_awaited_once()

    async def test_shutdown_disconnected(self):
        bridge=Mock()
        bridge.client.reset_overlay.side_effect=OSError()
        listener=Mock(wait=AsyncMock(return_value=False),aclose=AsyncMock())
        await listen(bridge,Mock(),ButtonDetector(),Mock(return_value=listener),AsyncMock())
        bridge.client.reset_overlay.assert_called()
        self.assertEqual(bridge.client.set_mic.call_args.args,(None,))


class TestRelayClient(unittest.TestCase):
    def test_mic_state_goes_to_relay_and_buttons_kept(self):
        from faceboard_muse.persistent import OverlayClient
        states = []

        class FakeRelay:
            def mic_state(self, state):
                states.append(state)
                return True

            def status(self):
                return {'connected': True}

            def wait_mic(self, timeout=None):
                return 'start'
        client = OverlayClient(2525, relay=FakeRelay())
        client.overlay = lambda: [
            {'id': 'yes', 'label': 'はい', 'enabled': True},
            {'id': 'microphone', 'label': 'マイク', 'enabled': True},
        ]
        patches = []
        client.patch = patches.append
        client.set_mic(True)
        client.set_mic(False, calling=True)
        client.set_mic(None)
        self.assertEqual(states, ['waiting', 'calling', 'waiting'])
        self.assertEqual([b['id'] for b in patches[0]['buttons']], ['yes', 'microphone'])
        self.assertTrue(client.has_mic())
        self.assertTrue(client.wait_press())
