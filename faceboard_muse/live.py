"""Start a call with the already paired official Muse Linux SDK."""
import asyncio


async def live(bridge, vm_id):
    from musegadget import __version__, config, muse_api, server_hosts, tls
    from musegadget.link_client import DeviceDescription, LinkSession
    from musegadget.voice_audio import LiveAudio
    from musegadget.voice_call import TRANSPORT_READY_TIMEOUT_S, VoiceCall

    tls.client_context()
    state, pairing = config.pairing_state()
    if state != config.VALID:
        raise RuntimeError('Muse pairing is not valid')
    owner = config.pairing_owner(pairing)
    vms, status = await asyncio.wait_for(asyncio.to_thread(
        muse_api.fetch_vms_with_status, pairing['access_token'],
        muse_api.api_root(pairing.get('api_url_v2', ''))
    ), muse_api.FETCH_TIMEOUT_S)
    matches = [vm for vm in vms if muse_api.vm_session_id(vm) == vm_id]
    if status != 200 or len(matches) != 1:
        raise RuntimeError('Muse VM not available')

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
        audio = LiveAudio()
        try:
            call = VoiceCall(session, device_id=pairing['node_id'], thread_id=None,
                             screen=True, on_event=bridge.on_event)
            return await call.run(audio.frames(), audio, realtime_input=True)
        finally:
            audio.close()
    finally:
        stop.set()
        try:
            await asyncio.wait_for(connection, 3)
        except asyncio.TimeoutError:
            connection.cancel()
            await asyncio.gather(connection, return_exceptions=True)
