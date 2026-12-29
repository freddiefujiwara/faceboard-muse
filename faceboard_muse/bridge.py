"""Caption state and local HTTP transport."""
import asyncio
import http.client
import time
import json
import re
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


def latest_phrase(text):
    """Return only the newest sentence of a cumulative transcript.

    Publishing the whole cumulative text showed the same sentence
    twice on displays that render the caption verbatim
    (「100。」と「100。100。」が交互に出て幅が変わり、左右に
    揺れるピロピロ). One phrase, sent once, cannot double up.
    A phrase repeated verbatim (わかりわかり) collapses to one.
    """
    phrases = re.findall(r'[^。！？!?\n]+[。！？!?]*|[。！？!?]+', text.strip())
    if not phrases:
        return ''
    phrase = phrases[-1].strip()
    half = len(phrase) // 2
    if half and phrase[:half] == phrase[half:]:
        phrase = phrase[:half]
    return phrase[-48:]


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
    """Transcript caption only.

    Call state (接続中…/通話中/待機中) is shown through POST /status
    by the persistent loop, never through this caption: putting the
    state here replaced the subtitle and made it flicker
    (ピロピロ) between state and transcript.
    """

    def __init__(self, client, retry_delay=0.25, min_interval=0.12):
        self.client = client
        self.retry_delay = retry_delay
        self.min_interval = min_interval
        self.response_id = None
        self.active = False
        self.finished = False
        self.text = ''
        self.changed = asyncio.Event()
        self.stopped = False
        self._pending_reset = False
        self._published = None
        self._published_at = None
        self._flush = False

    def update(self, text):
        text = clean(text)
        if text == self.text:
            return  # Same caption: do not redraw (flicker).
        self.text = text
        self.changed.set()

    def on_event(self, event):
        """SDK callback. No network or blocking I/O here."""
        name = type(event).__name__
        if name == 'ResponseStarted':
            self.response_id = event.response_id
            self.active = True
            self.finished = False
            # Keep the previous caption on screen until the new
            # response produces text: clearing here inserted an
            # empty flash between sentences.
            self._pending_reset = True
        elif name == 'PlaybackFlushed':
            if self.active and self.response_id in event.response_ids:
                self.active = False
                # Keep the final caption; the call loop clears it
                # when the call ends.
        elif name in ('TranscriptDelta', 'TranscriptDone', 'ResponseDone'):
            if not self.active or event.response_id != self.response_id:
                return
            if name == 'ResponseDone':
                if event.status not in ('completed', None):
                    self.active = False
            elif not self.finished:
                if name == 'TranscriptDone':
                    self.finished = True
                    self._pending_reset = False
                    # The final sentence bypasses the coalescing
                    # interval so it is shown in full, not swallowed
                    # by the end-of-call clear.
                    self._flush = True
                    self.update(event.text)
                    self.changed.set()
                elif self._pending_reset:
                    self._pending_reset = False
                    self.update(event.text)
                elif event.text.startswith(self.text) and self.text:
                    # Cumulative snapshot delta: replace, do not
                    # append (that showed 何か気づ何か気づ duplicates).
                    self.update(event.text)
                elif self.text.endswith(event.text) and event.text:
                    # The final sentence sent again as a chunk:
                    # appending grew 100。 into 100。100。100。 and
                    # the caption alternated one/two copies.
                    pass
                else:
                    self.update(self.text + event.text)

    def close(self, clear=True):
        self.stopped = True
        if clear:
            self.update('')
            self.changed.set()
        else:
            self.changed.set()

    def publication(self):
        # Send the newest phrase only, never the cumulative text:
        # see latest_phrase for the doubling this prevents.
        return self.client.set_caption, (latest_phrase(self.text),)

    async def run(self):
        # Retry the latest value, never a stale queued transcript.
        # Coalesce rapid delta updates for min_interval so the
        # caption does not blink on every token, and never publish
        # the same caption twice.
        while True:
            await self.changed.wait()
            # Publish immediately when the last publish is old
            # enough; only rapid-fire updates wait out the interval
            # and coalesce into the latest text.
            if self._published_at is not None and not self._flush:
                wait = self.min_interval - (time.monotonic() - self._published_at)
                if wait > 0:
                    await asyncio.sleep(wait)
            self.changed.clear()
            self._flush = False
            send, args = self.publication()
            if args == self._published:
                if self.stopped:
                    return
                continue
            try:
                await asyncio.to_thread(send, *args)
                self._published = args
                self._published_at = time.monotonic()
            except (OSError, http.client.HTTPException, FaceboardError):
                if self.stopped:
                    raise FaceboardError('Caption delivery failed') from None
                await asyncio.sleep(self.retry_delay)
                self.changed.set()
            if self.stopped and not self.changed.is_set():
                return
