import asyncio
import http.client
import json
import unittest
from dataclasses import make_dataclass
from unittest.mock import Mock, patch
from faceboard_muse.bridge import Bridge, FaceboardClient, FaceboardError, clean
from faceboard_muse.cli import ResponseStarted, TranscriptDelta, TranscriptDone

ResponseDone = make_dataclass('ResponseDone', ['response_id', 'status'])
PlaybackFlushed = make_dataclass('PlaybackFlushed', ['response_ids'])


class TestText(unittest.TestCase):
    def test_clean(self):
        self.assertEqual(clean('a\0\x85\ud800\n\t😀b', 4), '\t😀b')
        self.assertEqual(clean('x'*3000), 'x'*2000)
        self.assertEqual(clean('😀'*1001), '😀'*1000)
        self.assertEqual(clean('x\x00\x85\ud800\n\t'), 'x\n\t')


class TestClient(unittest.TestCase):
    def setUp(self):
        self.client = FaceboardClient()

    def test_port(self):
        with self.assertRaises(ValueError):
            FaceboardClient(0)

    def test_request(self):
        with patch('http.client.HTTPConnection') as conn:
            response = conn.return_value.getresponse.return_value
            response.status = 200
            response.read.return_value = b'{}'
            self.assertEqual(self.client.request('GET', '/state'), (200, b'{}'))
            self.client.request('POST', '/status', {'id': 'a'})
            conn.return_value.request.assert_called_with('POST', '/status', body='{"id": "a"}',
                headers={'Content-Type': 'application/json', 'X-Faceboard': '1'})
            conn.return_value.close.assert_called()

    def test_state(self):
        states = [(500, b''), (200, b'[]'), (200, b'{}'), (200, b'bad'),
                  (200, b'{"screen":{"id":1}}'), (200, b'{"screen":{"id":""}}')]
        for reply in states:
            with self.subTest(reply=reply), patch.object(self.client, 'request', return_value=reply):
                with self.assertRaises(FaceboardError):
                    self.client.screen()
        with patch.object(self.client,'request',return_value=(200,b'{"screen":{"id":"a"}}')):
            self.assertEqual(self.client.screen(),'a')

    def test_caption(self):
        cases = [
            (['a'], [200], False),
            (['a'], [500], True),
            (['a', 'a'], [409], True),
            (['a', 'b'], [400, 200], False),
            (['a', 'b'], [400, 409], True),
        ]
        for ids, statuses, error in cases:
            with self.subTest(ids=ids,statuses=statuses), patch.object(self.client,'screen', side_effect=ids), patch.object(self.client,'request', side_effect=[(s,b'') for s in statuses]) as req:
                if error:
                    with self.assertRaises(FaceboardError):
                        self.client.set_caption('hello')
                else:
                    self.client.set_caption('hello')
                req.assert_called_with('POST','/status',{'id':ids[-1],'caption':'hello'})


class TestBridge(unittest.IsolatedAsyncioTestCase):
    async def test_events(self):
        b=Bridge(Mock())
        b.on_event(TranscriptDelta('old','ignored'))
        b.on_event(ResponseStarted('a'))
        b.on_event(PlaybackFlushed(('b',)))
        b.on_event(TranscriptDelta('b','ignored'))
        b.on_event(TranscriptDelta('a','hello'))
        b.on_event(TranscriptDelta('a',' world'))
        self.assertEqual(b.text,'hello world')
        b.on_event(ResponseDone('a','completed'))
        b.on_event(TranscriptDone('a','complete'))
        b.on_event(TranscriptDelta('a','late'))
        b.on_event(object())
        self.assertEqual(b.text,'complete')
        b.on_event(PlaybackFlushed(('a',)))
        b.on_event(PlaybackFlushed(('a',)))
        b.on_event(TranscriptDone('a','late'))
        self.assertEqual(b.text,'')
        b.on_event(ResponseStarted(None))
        b.on_event(TranscriptDelta(None,'new'))
        b.on_event(ResponseDone(None,None))
        self.assertEqual(b.text,'new')
        b.on_event(ResponseDone(None,'cancelled'))
        self.assertEqual(b.text,'')

    async def test_coalescing(self):
        client=Mock()
        b=Bridge(client,0)
        b.update('one')
        b.update('two')
        b.close(False)
        await b.run()
        client.set_caption.assert_called_once_with('two')

    async def test_retry_and_close(self):
        client=Mock()
        b=Bridge(client,0)
        def send(text):
            if client.set_caption.call_count == 1:
                raise OSError()
        client.set_caption.side_effect=send
        b.update('one')
        runner=asyncio.create_task(b.run())
        for _ in range(100):
            if client.set_caption.call_count >= 2:
                break
            await asyncio.sleep(.001)
        b.close()
        await asyncio.wait_for(runner,1)
        self.assertGreaterEqual(client.set_caption.call_count,2)
        client.set_caption.assert_called_with('')

    async def test_failure_at_shutdown(self):
        client=Mock()
        client.set_caption.side_effect=FaceboardError()
        b=Bridge(client)
        b.close()
        with self.assertRaises(FaceboardError):
            await b.run()
        client.set_caption.assert_called_once_with('')
