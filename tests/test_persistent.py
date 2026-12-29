import asyncio
import sys
import unittest
from unittest.mock import AsyncMock, Mock, patch

from faceboard_muse.bridge import FaceboardError
from faceboard_muse.persistent import OverlayClient, ButtonDetector, button_loop, set_mic, listen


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
        with patch.object(self.client,'overlay',return_value=[other,{'id':'microphone'}]),patch.object(self.client,'patch') as send:
            self.client.set_mic(True)
            send.assert_called_with({'buttons':[other,{'id':'microphone','label':'マイク','icon':'microphone','enabled':True}]})
            self.client.set_mic(None)
            send.assert_called_with({'buttons':[other]})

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
        client.set_mic.side_effect=OSError()
        self.assertFalse(await set_mic(client,None))

    async def test_listen(self):
        bridge=Mock()
        bridge.client.wait_press.return_value=True
        audio=Mock()
        listeners=[Mock(wait=AsyncMock(return_value=True),aclose=AsyncMock()) for _ in range(2)]
        listeners.append(Mock(wait=AsyncMock(return_value=False),aclose=AsyncMock()))
        invoke=AsyncMock(side_effect=[OSError(),None])
        await listen(bridge,audio,ButtonDetector(),Mock(side_effect=listeners),invoke)
        self.assertEqual(invoke.await_count,2)
        for listener in listeners:
            listener.aclose.assert_awaited_once()
        self.assertFalse(bridge.active)
        self.assertEqual(bridge.update.call_count,2)
        self.assertEqual(bridge.client.set_mic.call_args.args,(None,))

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
        bridge.client.wait_press.return_value=True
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
        async def call(listener):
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

    async def test_shutdown_disconnected(self):
        bridge=Mock()
        bridge.client.reset_overlay.side_effect=OSError()
        listener=Mock(wait=AsyncMock(return_value=False),aclose=AsyncMock())
        await listen(bridge,Mock(),ButtonDetector(),Mock(return_value=listener),AsyncMock())
        bridge.client.reset_overlay.assert_called()
        self.assertEqual(bridge.client.set_mic.call_args.args,(None,))
