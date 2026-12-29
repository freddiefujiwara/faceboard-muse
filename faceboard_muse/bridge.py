"""Caption state and local HTTP transport."""
import asyncio
import http.client
import json
import unicodedata


def clean(text, limit=2000):
    """Keep the most recent text within the UTF-16 limit."""
    result = []
    size = 0
    for char in reversed(text):
        if unicodedata.category(char) in ('Cc', 'Cs') and char not in '\n\t':
            continue
        units = 2 if ord(char) > 0xffff else 1
        if size + units > limit:
            break
        result.append(char)
        size += units
    return ''.join(reversed(result))


class FaceboardError(RuntimeError):
    """The local display did not accept a caption."""


class FaceboardClient:
    def __init__(self, port=2525, timeout=2):
        if not 1 <= port <= 65535:
            raise ValueError('Invalid port')
        self.port = port
        self.timeout = timeout

    def request(self, method, path, payload=None):
        con = http.client.HTTPConnection('127.0.0.1', self.port, timeout=self.timeout)
        try:
            data = None if payload is None else json.dumps(payload)
            con.request(method, path, body=data, headers={
                'Content-Type': 'application/json', 'X-Faceboard': '1'
            })
            reply = con.getresponse()
            return reply.status, reply.read()
        finally:
            con.close()

    def screen(self):
        status, body = self.request('GET', '/state')
        if status != 200:
            raise FaceboardError('State unavailable')
        try:
            screen_id = json.loads(body)['screen']['id']
            if not isinstance(screen_id, str) or not screen_id:
                raise ValueError()
        except (TypeError, KeyError, ValueError) as exc:
            raise FaceboardError('No active screen') from exc
        return screen_id

    def set_caption(self, text):
        screen_id = self.screen()
        status, _ = self.request('POST', '/status', {'id': screen_id, 'caption': text})
        if status in (400, 409):
            next_id = self.screen()
            if next_id != screen_id:
                status, _ = self.request('POST', '/status', {'id': next_id, 'caption': text})
        if not 200 <= status < 300:
            raise FaceboardError('Caption rejected')


class Bridge:
    def __init__(self, client, retry_delay=0.25):
        self.client = client
        self.retry_delay = retry_delay
        self.response_id = None
        self.active = False
        self.finished = False
        self.text = ''
        self.changed = asyncio.Event()
        self.stopped = False

    def update(self, text):
        self.text = clean(text)
        self.changed.set()

    def on_event(self, event):
        """SDK callback. No network or blocking I/O here."""
        name = type(event).__name__
        if name == 'ResponseStarted':
            self.response_id = event.response_id
            self.active = True
            self.finished = False
            self.update('')
        elif name == 'PlaybackFlushed':
            if self.active and self.response_id in event.response_ids:
                self.active = False
                self.update('')
        elif name in ('TranscriptDelta', 'TranscriptDone', 'ResponseDone'):
            if not self.active or event.response_id != self.response_id:
                return
            if name == 'ResponseDone':
                if event.status not in ('completed', None):
                    self.active = False
                    self.update('')
            elif not self.finished:
                if name == 'TranscriptDone':
                    self.finished = True
                    self.update(event.text)
                else:
                    self.update(self.text + event.text)

    def close(self, clear=True):
        self.stopped = True
        if clear:
            self.update('')
        else:
            self.changed.set()

    def publication(self):
        return self.client.set_caption, (self.text,)

    async def run(self):
        # Retry the latest value, never a stale queued transcript.
        while True:
            await self.changed.wait()
            self.changed.clear()
            try:
                send, args = self.publication()
                await asyncio.to_thread(send, *args)
            except (OSError, http.client.HTTPException, FaceboardError):
                if self.stopped:
                    raise FaceboardError('Caption delivery failed') from None
                await asyncio.sleep(self.retry_delay)
                self.changed.set()
            if self.stopped and not self.changed.is_set():
                return
