import asyncio
import http.client
import json
import unittest
from dataclasses import make_dataclass
from unittest.mock import Mock, patch
from faceboard_muse.bridge import Bridge, FaceboardClient, FaceboardError, clean, latest_phrase
from faceboard_muse.cli import ResponseStarted, TranscriptDelta, TranscriptDone

ResponseDone = make_dataclass('ResponseDone', ['response_id', 'status'])
PlaybackFlushed = make_dataclass('PlaybackFlushed', ['response_ids'])


class TestText(unittest.TestCase):
    def test_clean(self):
        self.assertEqual(clean('a\0\x85\ud800\n\t😀b', 4), '\t😀b')
        self.assertEqual(clean('x'*3000), 'x'*2000)
        self.assertEqual(clean('😀'*1001), '😀'*1000)
        self.assertEqual(clean('x\x00\x85\ud800\n\t'), 'x\n\t')


class TestLatestPhrase(unittest.TestCase):
    def test_single_phrase_only(self):
        self.assertEqual(latest_phrase(''), '')
        self.assertEqual(latest_phrase('100。'), '100。')
        # Cumulative repeats must not double up on screen.
        self.assertEqual(latest_phrase('100。100。'), '100。')
        self.assertEqual(latest_phrase('はい、数えますね。100。'), '100。')
        self.assertEqual(latest_phrase('わかりわかり'), 'わかり')
        self.assertEqual(latest_phrase('わかりました、ずっと喋'), 'わかりました、ずっと喋')
        long=''.join(chr(0x3042+i) for i in range(60))
        self.assertEqual(latest_phrase(long), long[-48:])
        self.assertEqual(latest_phrase('！？'), '！？')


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
        # No empty flash: the final caption stays until the call ends.
        self.assertEqual(b.text,'complete')
        b.on_event(ResponseStarted(None))
        b.on_event(TranscriptDelta(None,'new'))
        b.on_event(ResponseDone(None,None))
        self.assertEqual(b.text,'new')
        b.on_event(ResponseDone(None,'cancelled'))
        self.assertEqual(b.text,'new')

    async def test_coalescing(self):
        client=Mock()
        b=Bridge(client,0,0)
        b.update('one')
        b.update('two')
        b.close(False)
        await b.run()
        client.set_caption.assert_called_once_with('two')

    async def test_retry_and_close(self):
        client=Mock()
        b=Bridge(client,0,0)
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


class TestNoFlicker(unittest.IsolatedAsyncioTestCase):
    async def test_cumulative_delta_and_no_empty_between_sentences(self):
        client=Mock()
        b=Bridge(client,0,0)
        b.on_event(ResponseStarted('a'))
        b.on_event(TranscriptDelta('a','何か気づ'))
        # Cumulative snapshot: must replace, not duplicate.
        b.on_event(TranscriptDelta('a','何か気づいて'))
        self.assertEqual(b.text,'何か気づいて')
        b.on_event(TranscriptDone('a','何か気づいてください。'))
        b.on_event(PlaybackFlushed(('a',)))
        # Next sentence: previous caption stays, no empty in between,
        # and the first delta replaces instead of appending.
        b.on_event(ResponseStarted('b'))
        self.assertEqual(b.text,'何か気づいてください。')
        b.on_event(TranscriptDelta('b','次の文'))
        self.assertEqual(b.text,'次の文')
        b.on_event(TranscriptDone('b','次の文です。'))
        self.assertEqual(b.text,'次の文です。')

    async def test_repeated_sentence_never_doubles(self):
        client=Mock()
        b=Bridge(client,0,0)
        b.on_event(ResponseStarted('a'))
        b.on_event(TranscriptDelta('a','100。'))
        # Cumulative snapshot with the sentence twice, then the
        # same sentence again as a chunk: neither may grow or
        # alternate the published caption.
        b.on_event(TranscriptDelta('a','100。100。'))
        b.on_event(TranscriptDelta('a','100。'))
        self.assertEqual(b.publication()[1],('100。',))
        b.on_event(TranscriptDone('a','100。100。'))
        self.assertEqual(b.publication()[1],('100。',))

    async def test_rapid_updates_coalesce_and_same_text_not_republished(self):
        client=Mock()
        b=Bridge(client,0,0.05)
        runner=asyncio.create_task(b.run())
        for text in ('あ','あい','あいう','あいうえ'):
            b.update(text)
            await asyncio.sleep(0.005)
        await asyncio.sleep(0.1)
        # First text immediately, rapid rest coalesced to the latest:
        # no empty, no repeats, no per-token blink.
        self.assertEqual([c.args for c in client.set_caption.call_args_list],
                         [('あ',),('あいうえ',)])
        b.update('あいうえ')
        await asyncio.sleep(0.08)
        self.assertEqual(client.set_caption.call_count,2)
        b.close()
        await asyncio.wait_for(runner,1)
        self.assertEqual([c.args for c in client.set_caption.call_args_list],
                         [('あ',),('あいうえ',),('',)])

    async def test_same_publication_skipped_and_done_flushes(self):
        client=Mock()
        b=Bridge(client,0,0.05)
        runner=asyncio.create_task(b.run())
        b.update('x')
        await asyncio.sleep(0.02)
        b.changed.set()  # spurious wake with the same caption
        await asyncio.sleep(0.08)
        self.assertEqual(client.set_caption.call_count,1)
        b.on_event(ResponseStarted('a'))
        b.on_event(TranscriptDone('a','確定文です。'))
        await asyncio.sleep(0.02)
        self.assertEqual(client.set_caption.call_args.args,('確定文です。',))
        b.close()
        await asyncio.wait_for(runner,1)

    async def test_close_without_change_returns(self):
        client=Mock()
        b=Bridge(client,0,0)
        runner=asyncio.create_task(b.run())
        b.update('x')
        await asyncio.sleep(0.02)
        b.update('')
        await asyncio.sleep(0.02)
        b.close(False)
        await asyncio.wait_for(runner,1)
        self.assertEqual([c.args for c in client.set_caption.call_args_list],
                         [('x',),('',)])
