"""Start a call with the already paired official Muse Linux SDK."""
import asyncio
import logging
import time
from datetime import datetime

# A manual press used to show 通話中 while the VM lookup and the
# Noise transport were still starting, then the 5 second speech
# timeout ended the call as no_speech before the user could speak.
# Manual presses therefore get a longer speech window, the screen
# shows 接続中… until the transport is ready, and the VM lookup is
# warmed/cached while waiting. The LinkSession/transport itself is
# created per call and stopped with it, so it is not reused across
# calls: reusing a stopped session (or holding an idle transport
# open indefinitely) is not a safe SDK contract we can rely on.
MANUAL_SPEECH_TIMEOUT_S = 20.0
WAKE_SPEECH_TIMEOUT_S = 5.0
VM_CACHE_TTL_S = 120.0
VM_WARM_INTERVAL_S = 60.0
# Fixed public VoiceCall.run() outcomes. Never log arbitrary SDK text.
CALL_END_REASONS = (
    "remote_stop", "remote_end", "idle_timeout", "overall_timeout", "no_speech",
)

# vm_id -> (owner, vm_auth_token, monotonic expiry). The token stays
# in memory only and is never logged.
_VM_CACHE = {}


class LiveUnavailable(RuntimeError):
    """The existing Muse pairing or selected VM is not ready to start a call."""


def log_timing(event, manual=None):
    """Log an activation timestamp for the journal (no identifiers)."""
    logging.info(
        'faceboard-muse timing event=%s at=%s manual=%s',
        event,
        datetime.now().astimezone().isoformat(timespec='milliseconds'),
        manual,
    )


async def _resolve_vm(vm_id):
    """Return (pairing, owner, vm_auth_token), using the warm cache."""
    from musegadget import config, muse_api

    state, pairing = config.pairing_state()
    if state != config.VALID:
        raise LiveUnavailable('Muse pairing is not valid')
    owner = config.pairing_owner(pairing)
    cached = _VM_CACHE.get(vm_id)
    if cached is not None and cached[0] == owner and cached[2] > time.monotonic():
        return pairing, owner, cached[1]
    vms, status = await asyncio.wait_for(asyncio.to_thread(
        muse_api.fetch_vms_with_status, pairing['access_token'],
        muse_api.api_root(pairing.get('api_url_v2', ''))
    ), muse_api.FETCH_TIMEOUT_S)
    matches = [vm for vm in vms if muse_api.vm_session_id(vm) == vm_id]
    if status != 200 or len(matches) != 1:
        raise LiveUnavailable('Muse VM not available')
    token = matches[0]['vm_auth_token']
    _VM_CACHE[vm_id] = (owner, token, time.monotonic() + VM_CACHE_TTL_S)
    return pairing, owner, token


async def warm_vm(vm_id):
    """Fetch and cache the VM lookup ahead of a press. Best effort."""
    try:
        await _resolve_vm(vm_id)
    except (LiveUnavailable, OSError, TimeoutError):
        logging.warning('faceboard-muse VM warm-up failed; will retry on press.')
        return False
    log_timing('vm_warm')
    return True


async def _warm_loop(vm_id, interval=VM_WARM_INTERVAL_S):
    while True:
        await warm_vm(vm_id)
        await asyncio.sleep(interval)


async def live(bridge, vm_id, audio=None, source=None, manual=False,
               on_ready=None):
    from musegadget import __version__, config, server_hosts, tls
    from musegadget.link_client import DeviceDescription, LinkSession
    from musegadget.voice_audio import LiveAudio
    from musegadget.voice_call import TRANSPORT_READY_TIMEOUT_S, VoiceCall

    tls.client_context()
    logging.getLogger("websockets").setLevel(logging.WARNING)
    pairing, owner, vm_auth_token = await _resolve_vm(vm_id)

    def unsupported(*args):
        return {'ok': False, 'error': 'unsupported command'}

    def on_event(event):
        if (type(event).__name__ in ('NoSpeech', 'SpeechTimeout')
                or getattr(event, 'status', None) == 'no_speech'):
            log_timing('no_speech', manual)
        bridge.on_event(event)

    session = LinkSession(
        noise_host=server_hosts.noise_host(pairing.get('noise_host')),
        vm_id=vm_id, vm_auth_token=vm_auth_token,
        app_id='hatch-web', register_device=False,
        device=DeviceDescription(pairing['node_id'], 'Muse voice', __version__, {}),
        run_command=unsupported, owner_guard=lambda: config.pairing_is(owner),
    )
    stop = asyncio.Event()
    connection = asyncio.create_task(session.run(stop))
    try:
        await session.wait_transport_ready(TRANSPORT_READY_TIMEOUT_S)
        log_timing('ready', manual)
        if on_ready is not None:
            await on_ready()
        owned = audio is None
        if owned:
            audio = LiveAudio()
        try:
            options = {}
            if source is not None:
                options = {
                    'speech_timeout': (MANUAL_SPEECH_TIMEOUT_S if manual
                                       else WAKE_SPEECH_TIMEOUT_S),
                    'speech_after_bytes': source.preroll_bytes,
                }
            call = VoiceCall(session, device_id=pairing['node_id'], thread_id=None,
                             screen=True, on_event=on_event, **options)
            from .avatar import output_for
            output = output_for(bridge, audio)
            started = time.monotonic()
            reason = "failed"
            try:
                result = await call.run(audio.frames() if source is None else source, output,
                                        realtime_input=True)
                reason = (result if isinstance(result, str) and result in CALL_END_REASONS
                          else "unknown")
                if isinstance(result, str) and 'no_speech' in result:
                    log_timing('no_speech', manual)
                return result
            except asyncio.CancelledError:
                reason = "cancelled"
                raise
            finally:
                logging.info(
                    'faceboard-muse call_end reason=%s elapsed_s=%.1f manual=%s',
                    reason, time.monotonic() - started, manual,
                )
                if output is not audio:
                    output.finish()
                if call.cleanup_cancelled:
                    raise asyncio.CancelledError()
                if call.cleanup_error is not None:
                    raise RuntimeError('Muse call cleanup failed')
        finally:
            if owned:
                audio.close()
    finally:
        stop.set()
        try:
            await asyncio.wait_for(connection, 3)
        except asyncio.TimeoutError:
            connection.cancel()
            await asyncio.gather(connection, return_exceptions=True)


async def persistent_live(bridge, vm_id, wake_word=False):
    from musegadget.voice_audio import LiveAudio
    from musegadget.wakeword_input import WakeWordInput
    from .persistent import ButtonDetector, listen

    detector = None
    if wake_word:
        from musegadget.wakeword import WakeWordDetector
        detector = WakeWordDetector()
    try:
        audio = LiveAudio()
        # Warm the VM lookup while waiting so a press does not pay
        # for it; refreshed before the cache entry expires.
        warm = asyncio.create_task(_warm_loop(vm_id))
        try:
            async def invoke(source, manual=False, on_ready=None):
                return await live(bridge, vm_id, audio=audio, source=source,
                                  manual=manual, on_ready=on_ready)
            await listen(bridge, audio, ButtonDetector(detector), WakeWordInput, invoke)
        finally:
            warm.cancel()
            await asyncio.gather(warm, return_exceptions=True)
            audio.close()
    finally:
        if detector is not None:
            detector.close()
