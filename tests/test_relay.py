import http.client
import json
import threading
import unittest

from faceboard_muse.relay import LocalRelay, Relay


def request(port, method, path, payload=None, headers=None):
    con = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
    body = None if payload is None else json.dumps(payload)
    con.request(method, path, body=body,
                headers={'Content-Type': 'application/json', **(headers or {})})
    response = con.getresponse()
    data = response.read()
    con.close()
    return response.status, json.loads(data) if data else None


class RelayTest(unittest.TestCase):
    def test_kernel_numbers_and_resume(self):
        relay = Relay(kind='local')
        sent = []
        detach = relay.attach_faceboard(sent.append)
        self.assertEqual(sent[0]['micEnabled'], True)
        accepted = relay.submit_intent(actor='muse', request={'action': 'tabs'})
        self.assertEqual(accepted, {'seq': 1, 'id': 'i-1'})
        self.assertEqual(sent[-1]['type'], 'intent')
        relay.from_faceboard({'type': 'result', 'seq': 1, 'ok': True,
                              'state': {'browser': {}}})
        seen = []
        relay.subscribe(1, seen.append)
        self.assertEqual(seen[-1]['type'], 'result')
        detach()
        self.assertIsNone(relay.submit_intent(request={'action': 'tabs'}))
        with self.assertRaises(ValueError):
            Relay(kind='sideways')

    def test_http_local_relay_mic_and_intent(self):
        relay = LocalRelay(port=0)
        relay.listen()
        self.addCleanup(relay.close)
        port = relay.port
        status, health = request(port, 'GET', '/health')
        self.assertEqual((status, health['kind'], health['micEnabled']),
                         (200, 'local', True))
        self.assertEqual(request(port, 'POST', '/intents',
                                 {'request': {'action': 'tabs'}})[0], 503)

        # faceboard stream in a thread
        frames = []
        con = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
        con.request('GET', '/faceboard/stream')
        response = con.getresponse()
        self.assertEqual(response.status, 200)

        def read_frames():
            while len(frames) < 3:
                line = response.readline().decode().strip()
                if line.startswith('data: '):
                    frames.append(json.loads(line[6:]))
        reader = threading.Thread(target=read_frames, daemon=True)
        reader.start()
        reader.join(timeout=2)
        self.assertEqual(frames[0]['type'], 'relay')

        # mic press from faceboard
        request(port, 'POST', '/faceboard/messages',
                {'type': 'mic', 'action': 'start'})
        self.assertEqual(relay.wait_mic(timeout=2), 'start')

        # mic-state down to faceboard
        relay.mic_state('calling')

        # browser intent matched by acceptance number
        def answer():
            import time
            time.sleep(0.2)
            request(port, 'POST', '/faceboard/messages',
                    {'type': 'result', 'seq': 1, 'id': 'i-1', 'ok': True})
        threading.Thread(target=answer, daemon=True).start()
        result = relay.browser_intent({'action': 'snapshot'})
        self.assertTrue(result['ok'])
        reader.join(timeout=2)
        self.assertEqual([f['type'] for f in frames],
                         ['relay', 'mic-state', 'intent'])
        con.close()

    def test_token_and_validation(self):
        relay = LocalRelay(port=0, token='tok')
        relay.listen()
        self.addCleanup(relay.close)
        self.assertEqual(request(relay.port, 'GET', '/state')[0], 401)
        auth = {'Authorization': 'Bearer tok'}
        self.assertEqual(request(relay.port, 'GET', '/state', headers=auth)[0], 200)
        self.assertEqual(request(relay.port, 'POST', '/intents', {},
                                 headers=auth)[0], 400)
        self.assertEqual(request(relay.port, 'POST', '/mic-state',
                                 {'state': 'bogus'}, headers=auth)[0], 400)
        self.assertEqual(request(relay.port, 'GET', '/nope', headers=auth)[0], 404)
        with self.assertRaises(ValueError):
            LocalRelay(port=0, host='0.0.0.0').listen()


if __name__ == '__main__':
    unittest.main()


class RelayEdgeTest(unittest.TestCase):
    def test_resync_stale_detach_and_unsubscribe(self):
        relay = Relay(kind='remote', history_limit=2)
        sent = []
        detach1 = relay.attach_faceboard(sent.append)
        detach2 = relay.attach_faceboard(sent.append)
        detach1()
        self.assertTrue(relay.status()['connected'])
        self.assertFalse(relay.status()['micEnabled'])
        for i in range(4):
            relay.from_faceboard({'type': 'event', 'event': {'i': i}})
        relay.from_faceboard('not-a-dict')
        seen = []
        unsubscribe = relay.subscribe(1, seen.append)
        self.assertEqual(seen[0]['type'], 'resync')
        unsubscribe()
        unsubscribe()
        self.assertFalse(relay.mic_state('bogus'))
        self.assertTrue(relay.mic_state('waiting'))
        detach2()
        self.assertFalse(relay.status()['connected'])

    def test_http_events_intents_and_errors(self):
        relay = LocalRelay(port=0, heartbeat_s=0.05)
        relay.listen()
        self.addCleanup(relay.close)
        port = relay.port
        # events SSE
        con = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
        con.request('GET', '/events?after=0')
        response = con.getresponse()
        self.assertEqual(response.status, 200)
        # faceboard attach + intent over HTTP
        fb = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
        fb.request('GET', '/faceboard/stream?after=0')
        fb_response = fb.getresponse()
        self.assertEqual(fb_response.status, 200)
        status, accepted = request(port, 'POST', '/intents',
                                   {'actor': 'dot', 'request': {'action': 'tabs'}})
        self.assertEqual((status, accepted['seq']), (202, 1))
        self.assertEqual(request(port, 'POST', '/mic-state',
                                 {'state': 'calling'})[0], 202)
        self.assertEqual(request(port, 'POST', '/faceboard/messages',
                                 {'type': 'bogus'})[0], 400)
        self.assertEqual(request(port, 'POST', '/nope', {})[0], 404)
        # invalid JSON and oversize
        raw = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
        raw.request('POST', '/intents', body='not json',
                    headers={'Content-Type': 'application/json'})
        self.assertEqual(raw.getresponse().status, 400)
        raw.close()
        raw = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
        raw.request('POST', '/intents',
                    body=json.dumps({'request': {'text': 'x' * 70000}}),
                    headers={'Content-Type': 'application/json'})
        self.assertEqual(raw.getresponse().status, 413)
        raw.close()
        import time
        time.sleep(0.2)
        con.close()
        fb.close()
        time.sleep(0.2)

    def test_browser_intent_offline_timeout_and_wait(self):
        relay = LocalRelay(port=0)
        with self.assertRaises(ConnectionError):
            relay.browser_intent({'action': 'tabs'})
        self.assertIsNone(relay.wait_mic(timeout=0.01))
        relay.relay.attach_faceboard(lambda message: None)
        with self.assertRaises(TimeoutError):
            relay.browser_intent({'action': 'tabs'}, timeout=0.05)
        relay.close()
        relay.close()


class RelayBranchTest(unittest.TestCase):
    def test_down_without_faceboard_and_replay_after(self):
        relay = Relay(kind='local')
        relay.mic_state('waiting')  # no faceboard attached
        sent = []
        relay.attach_faceboard(sent.append, after=0)
        self.assertEqual([m['type'] for m in sent], ['relay', 'mic-state'])
        sent2 = []
        relay.attach_faceboard(sent2.append, after=99)
        self.assertEqual([m['type'] for m in sent2], ['relay'])

    def test_result_without_waiter_and_status(self):
        relay = LocalRelay(port=0)
        relay.relay.from_faceboard({'type': 'result', 'seq': 99, 'ok': True})
        self.assertEqual(relay.status()['kind'], 'local')
        self.assertTrue(relay.mic_state('waiting'))

    def test_post_unauthorized(self):
        relay = LocalRelay(port=0, token='tok')
        relay.listen()
        self.addCleanup(relay.close)
        self.assertEqual(request(relay.port, 'POST', '/intents',
                                 {'request': {}})[0], 401)
