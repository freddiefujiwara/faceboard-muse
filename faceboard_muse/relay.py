"""Embedded local relay: faceboard-muse is a local server that uses
the faceboard-relay protocol kernel internally.

The protocol is HTTP. Faceboard dials http://127.0.0.1:8787 and
stays connected (SSE stream + POST messages); this adapter is the
controller and owns only the voice peer and microphone management.
The same envelope (intent, acceptance number, result, state flow)
runs over https to the ze relay for Dot. Keep in sync with
faceboard-relay; once it is published, this module becomes a
dependency instead of a copy.
"""
import json
import queue
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PROTOCOL = 1
DEFAULT_RELAY_PORT = 8787
DEFAULT_RELAY_HOST = '127.0.0.1'
MAX_BODY = 65536


class Relay:
    """The protocol kernel: numbering, history, forwarding."""

    def __init__(self, kind='local', history_limit=1000):
        if kind not in ('local', 'remote'):
            raise ValueError('Invalid relay kind')
        self.kind = kind
        self.history_limit = history_limit
        self.boot_id = uuid.uuid4().hex
        self._lock = threading.Lock()
        self._faceboard_send = None
        self._last_state = None
        self._seq = 0
        self._stream_seq = 0
        self._down_seq = 0
        self._stream_history = []
        self._down_history = []
        self._listeners = []

    @property
    def mic_enabled(self):
        return self.kind == 'local'

    def status(self):
        with self._lock:
            return {
                'ok': True, 'protocol': PROTOCOL, 'bootId': self.boot_id,
                'kind': self.kind, 'micEnabled': self.mic_enabled,
                'connected': self._faceboard_send is not None,
                'lastStreamSeq': self._stream_seq,
                'lastDownSeq': self._down_seq,
                'state': self._last_state,
            }

    def _publish(self, message):
        entry = {**message, 'streamSeq': self._stream_seq + 1,
                 'bootId': self.boot_id}
        self._stream_seq += 1
        self._stream_history.append(entry)
        del self._stream_history[:-self.history_limit]
        for listener in list(self._listeners):
            listener(entry)
        return entry

    def _down(self, message):
        entry = {**message, 'downSeq': self._down_seq + 1,
                 'bootId': self.boot_id}
        self._down_seq += 1
        self._down_history.append(entry)
        del self._down_history[:-self.history_limit]
        if self._faceboard_send is not None:
            self._faceboard_send(entry)
        return entry

    def attach_faceboard(self, send, after=0):
        with self._lock:
            self._faceboard_send = send
            send({'type': 'relay', 'protocol': PROTOCOL, 'kind': self.kind,
                  'micEnabled': self.mic_enabled, 'bootId': self.boot_id})
            for entry in self._down_history:
                if entry['downSeq'] > after:
                    send(entry)
            self._publish({'type': 'relay', 'event': 'attached',
                           'kind': self.kind, 'micEnabled': self.mic_enabled})

        def detach():
            with self._lock:
                if self._faceboard_send is not send:
                    return
                self._faceboard_send = None
                self._publish({'type': 'relay', 'event': 'detached',
                               'kind': self.kind,
                               'micEnabled': self.mic_enabled})
        return detach

    def from_faceboard(self, message):
        with self._lock:
            if isinstance(message, dict) and message.get('state'):
                self._last_state = message['state']
            return self._publish(message if isinstance(message, dict)
                                 else {'type': 'event', 'event': message})

    def submit_intent(self, actor='custom', request=None, intent_id=None):
        with self._lock:
            if self._faceboard_send is None:
                return None
            self._seq += 1
            intent = {
                'type': 'intent', 'seq': self._seq,
                'id': intent_id or 'i-%d' % self._seq,
                'actor': actor or 'custom', 'request': request,
            }
            self._down(intent)
            return {'seq': intent['seq'], 'id': intent['id']}

    def mic_state(self, state):
        if state not in ('waiting', 'connecting', 'calling'):
            return False
        with self._lock:
            self._down({'type': 'mic-state', 'state': state})
        return True

    def subscribe(self, after, listener):
        with self._lock:
            oldest = (self._stream_history[0]['streamSeq']
                      if self._stream_history else self._stream_seq + 1)
            if after > 0 and after < oldest - 1:
                listener({'type': 'resync', 'streamSeq': self._stream_seq,
                          'bootId': self.boot_id, 'state': self._last_state,
                          'connected': self._faceboard_send is not None,
                          'kind': self.kind, 'micEnabled': self.mic_enabled})
            else:
                for entry in self._stream_history:
                    if entry['streamSeq'] > after:
                        listener(entry)
            self._listeners.append(listener)

        def unsubscribe():
            with self._lock:
                if listener in self._listeners:
                    self._listeners.remove(listener)
        return unsubscribe


class LocalRelay:
    """HTTP server + adapter-facing microphone/intent helpers."""

    def __init__(self, port=DEFAULT_RELAY_PORT, host=DEFAULT_RELAY_HOST,
                 token='', heartbeat_s=15):
        self.relay = Relay(kind='local')
        self.port = port
        self.host = host
        self.token = token
        self.heartbeat_s = heartbeat_s
        self._server = None
        self._thread = None
        self._mic_presses = queue.Queue()
        self._results = {}
        self._results_lock = threading.Lock()
        self.relay.subscribe(0, self._on_message)

    def _on_message(self, message):
        if message.get('type') == 'mic':
            self._mic_presses.put(message.get('action'))
        if message.get('type') == 'result':
            with self._results_lock:
                waiter = self._results.pop(message.get('seq'), None)
            if waiter is not None:
                waiter.put(message)

    def listen(self):
        loopback = self.host in ('127.0.0.1', 'localhost', '::1')
        if not loopback and not self.token:
            raise ValueError('token is required for a non-loopback bind')
        relay, token, heartbeat_s = self.relay, self.token, self.heartbeat_s

        class Handler(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, *args):
                pass

            def _json(self, status, value):
                body = json.dumps(value).encode()
                self.send_response(status)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _authorized(self):
                return not token or \
                    self.headers.get('Authorization') == 'Bearer ' + token

            def _body(self):
                length = int(self.headers.get('Content-Length') or 0)
                if length > MAX_BODY:
                    raise ValueError('Request too large')
                return json.loads(self.rfile.read(length) or b'null')

            def _sse(self, register):
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream')
                self.send_header('Cache-Control', 'no-store')
                self.end_headers()
                lock = threading.Lock()

                def send(message):
                    data = ('data: ' + json.dumps(message) + '\n\n').encode()
                    with lock:
                        self.wfile.write(data)
                        self.wfile.flush()
                cleanup = register(send)
                try:
                    while True:
                        self.wfile.write(b': heartbeat\n\n')
                        self.wfile.flush()
                        threading.Event().wait(heartbeat_s)
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass
                finally:
                    cleanup()

            def do_GET(self):
                path, _, query = self.path.partition('?')
                params = dict(p.split('=', 1) for p in query.split('&') if '=' in p)
                after = int(params.get('after') or 0) \
                    if (params.get('after') or '0').isdigit() else 0
                if path == '/health':
                    return self._json(200, relay.status())
                if not self._authorized():
                    return self._json(401, {'error': 'unauthorized'})
                if path == '/faceboard/stream':
                    return self._sse(
                        lambda send: relay.attach_faceboard(send, after))
                if path == '/events':
                    return self._sse(
                        lambda send: relay.subscribe(after, send))
                if path == '/state':
                    return self._json(200, relay.status())
                return self._json(404, {'error': 'not found'})

            def do_POST(self):
                if not self._authorized():
                    return self._json(401, {'error': 'unauthorized'})
                try:
                    payload = self._body()
                except ValueError as exc:
                    status = 413 if 'large' in str(exc) else 400
                    return self._json(status, {'error': str(exc)})
                if self.path == '/faceboard/messages':
                    if not isinstance(payload, dict) or payload.get('type') not in (
                            'hello', 'accepted', 'result', 'event', 'mic', 'state'):
                        return self._json(400, {'error': 'invalid message'})
                    entry = relay.from_faceboard(payload)
                    return self._json(202, {'streamSeq': entry['streamSeq']})
                if self.path == '/intents':
                    if not isinstance(payload, dict) or \
                            not isinstance(payload.get('request'), dict):
                        return self._json(400, {'error': 'invalid intent'})
                    accepted = relay.submit_intent(
                        actor=payload.get('actor'),
                        request=payload['request'],
                        intent_id=payload.get('id'))
                    if accepted is None:
                        return self._json(503, {'error': 'faceboard_offline'})
                    return self._json(202, accepted)
                if self.path == '/mic-state':
                    state = payload.get('state') if isinstance(payload, dict) else None
                    if not relay.mic_state(state):
                        return self._json(400, {'error': 'invalid mic state'})
                    return self._json(202, {'ok': True})
                return self._json(404, {'error': 'not found'})

        self._server = ThreadingHTTPServer((self.host, self.port), Handler)
        self._server.daemon_threads = True
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(
            target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return {'port': self.port, 'host': self.host}

    def close(self):
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None

    def status(self):
        return self.relay.status()

    def mic_state(self, state):
        return self.relay.mic_state(state)

    def wait_mic(self, timeout=None):
        """Next microphone press action ('start'/'stop'), or None."""
        try:
            return self._mic_presses.get(timeout=timeout)
        except queue.Empty:
            return None

    def browser_intent(self, request, actor='muse', timeout=30):
        waiter = queue.Queue()
        with self._results_lock:
            accepted = self.relay.submit_intent(actor=actor, request=request)
            if accepted is None:
                raise ConnectionError('faceboard_offline')
            self._results[accepted['seq']] = waiter
        try:
            return waiter.get(timeout=timeout)
        except queue.Empty:
            with self._results_lock:
                self._results.pop(accepted['seq'], None)
            raise TimeoutError('relay result timeout') from None
