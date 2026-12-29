"""Start a call with the already paired official Muse Linux SDK."""
import asyncio
import logging


class LiveUnavailable(RuntimeError):
    """The existing Muse pairing or selected VM is not ready to start a call."""


async def live(bridge, vm_id, audio=None, source=None):
    from musegadget import __version__, config, muse_api, server_hosts, tls
    from musegadget.link_client import DeviceDescription, LinkSession
    from musegadget.voice_audio import LiveAudio
    from musegadget.voice_call import TRANSPORT_READY_TIMEOUT_S, VoiceCall

    tls.client_context()
    logging.getLogger("websockets").setLevel(logging.WARNING)
    state, pairing = config.pairing_state()
    if state != config.VALID:
        raise LiveUnavailable('Muse pairing is not valid')
    owner = config.pairing_owner(pairing)
    vms, status = await asyncio.wait_for(asyncio.to_thread(
        muse_api.fetch_vms_with_status, pairing['access_token'],
        muse_api.api_root(pairing.get('api_url_v2', ''))
    ), muse_api.FETCH_TIMEOUT_S)
    matches = [vm for vm in vms if muse_api.vm_session_id(vm) == vm_id]
    if status != 200 or len(matches) != 1:
        raise LiveUnavailable('Muse VM not available')

    def unsupported(*args):
        return {'ok': False, 'error': 'unsupported command'}

    session = LinkSession(
        noise_host=server_hosts.noise_host(pairing.get('noise_host')),
        vm_id=vm_id, vm_auth_token=matches[0]['vm_auth_token'],
        app_id='hatch-web', register_device=False,
        device=DeviceDescription(pairing['node_id'], 'Muse voice', __version__, {}),
        run_command=unsupported, owner_guard=lambda: config.pairing_is(owner),
    )
    stop = asyncio.Event()
    connection = asyncio.create_task(session.run(stop))
    try:
        await session.wait_transport_ready(TRANSPORT_READY_TIMEOUT_S)
        owned = audio is None
        if owned:
            audio = LiveAudio()
        try:
            options = {}
            if source is not None:
                options = {'speech_timeout': 5.0, 'speech_after_bytes': source.preroll_bytes}
            call = VoiceCall(session, device_id=pairing['node_id'], thread_id=None,
                             screen=True, on_event=bridge.on_event, **options)
            from .avatar import output_for
            output = output_for(bridge, audio)
            try:
                return await call.run(audio.frames() if source is None else source, output,
                                      realtime_input=True)
            finally:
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
        try:
            async def invoke(source):
                return await live(bridge, vm_id, audio=audio, source=source)
            await listen(bridge, audio, ButtonDetector(detector), WakeWordInput, invoke)
        finally:
            audio.close()
    finally:
        if detector is not None:
            detector.close()
