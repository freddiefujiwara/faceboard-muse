import asyncio
import sys
import types
import unittest
from unittest.mock import AsyncMock, Mock, patch
from faceboard_muse import live as live_mod
from faceboard_muse.live import LiveUnavailable, live, warm_vm, _warm_loop


class TestLive(unittest.IsolatedAsyncioTestCase):
    async def test_live_paths(self):
        for case in ('invalid','bad_status','bad_vm','transport_error','call_error','timeout','ok','shared','cleanup_error','cleanup_cancelled','avatar','remote_stop','remote_end','idle_timeout','overall_timeout','no_speech','unknown','cancelled'):
            with self.subTest(case=case):
                config=Mock(VALID='valid')
                config.pairing_state.return_value=('invalid' if case=='invalid' else 'valid',{'access_token':'fake','node_id':'node'})
                config.pairing_owner.return_value='owner'
                api=Mock(FETCH_TIMEOUT_S=1)
                api.fetch_vms_with_status.return_value=([{'vm_auth_token':'fake'}],403 if case=='bad_status' else 200)
                api.vm_session_id.return_value='other' if case=='bad_vm' else 'vm'
                session=Mock()
                async def connect(stop):
                    await stop.wait()
                    if case=='timeout':
                        await asyncio.sleep(60)
                session.run=AsyncMock(side_effect=connect)
                session.wait_transport_ready=AsyncMock(side_effect=RuntimeError() if case=='transport_error' else None)
                link=Mock(LinkSession=Mock(return_value=session))
                audio=Mock()
                audio_mod=Mock(LiveAudio=Mock(return_value=audio))
                call=Mock(cleanup_error='failed' if case=='cleanup_error' else None,cleanup_cancelled=case=='cleanup_cancelled',run=AsyncMock(side_effect=RuntimeError() if case=='call_error' else None))
                if case in live_mod.CALL_END_REASONS:
                    call.run.return_value = case
                elif case == 'unknown':
                    call.run.return_value = 'PRIVATE SDK PAYLOAD'
                elif case == 'cancelled':
                    call.run.side_effect = asyncio.CancelledError()
                voice=Mock(TRANSPORT_READY_TIMEOUT_S=1,VoiceCall=Mock(return_value=call))
                package=types.ModuleType('musegadget')
                package.__version__='fake'
                package.config=config
                package.muse_api=api
                package.server_hosts=Mock()
                package.tls=Mock()
                bridge=Mock()
                if case=='avatar':
                    from faceboard_muse.avatar import AvatarBridge
                    bridge=AvatarBridge(Mock(),{})
                modules={'musegadget':package,
                    'musegadget.link_client':link,'musegadget.voice_audio':audio_mod,
                    'musegadget.voice_call':voice}
                with patch.dict(sys.modules,modules):
                    if case in ('invalid','bad_vm','bad_status'):
                        with self.assertRaises(LiveUnavailable):
                            await live(bridge,'vm')
                    elif case in ('transport_error','call_error','cleanup_error'):
                        with self.assertRaises(RuntimeError):
                            await live(bridge,'vm')
                    elif case=='shared':
                        source=Mock(preroll_bytes=100)
                        ready=AsyncMock()
                        await live(bridge,'vm',audio=audio,source=source,
                                   manual=True,on_ready=ready)
                        call.run.assert_awaited_once_with(source,audio,realtime_input=True)
                        audio.close.assert_not_called()
                        ready.assert_awaited_once()
                        # Manual press: 20s speech window, not 5s.
                        self.assertEqual(voice.VoiceCall.call_args.kwargs['speech_timeout'],20.0)
                    elif case == 'cancelled':
                        with self.assertLogs(level='INFO') as logs:
                            with self.assertRaises(asyncio.CancelledError):
                                await live(bridge,'vm')
                        self.assertTrue(any('call_end reason=cancelled' in line
                                            for line in logs.output))
                    elif case in (*live_mod.CALL_END_REASONS, 'unknown'):
                        with self.assertLogs(level='INFO') as logs:
                            await live(bridge,'vm')
                        self.assertTrue(any('call_end reason=' + case in line
                                            and 'elapsed_s=' in line for line in logs.output))
                        self.assertNotIn('PRIVATE SDK PAYLOAD', '\n'.join(logs.output))
                    elif case=='cleanup_cancelled':
                        with self.assertRaises(asyncio.CancelledError):
                            await live(bridge,'vm')
                    else:
                        await live(bridge,'vm')
                if case in ('ok','timeout','call_error'):
                    audio.close.assert_called_once()
                    kwargs=link.LinkSession.call_args.kwargs
                    # Verified on real hardware: the link session must use
                    # app_id='hatch-web' or the call does not start.
                    self.assertEqual(kwargs['app_id'],'hatch-web')
                    self.assertFalse(kwargs['register_device'])
                    # Speech events must reach the Faceboard caption bridge.
                    voice_kwargs=voice.VoiceCall.call_args.kwargs
                    event=Mock(status='no_speech')
                    with self.assertLogs(level='INFO') as logs:
                        voice_kwargs['on_event'](event)
                    bridge.on_event.assert_called_once_with(event)
                    voice_kwargs['on_event'](Mock(status='completed'))
                    self.assertEqual(bridge.on_event.call_count,2)
                    self.assertTrue(any('event=no_speech' in line
                                        for line in logs.output))
                if case=='ok':
                    # Verified argument order: frames first, then the audio
                    # output, with realtime input enabled.
                    call.run.assert_awaited_once_with(
                        audio.frames(),audio,realtime_input=True)
                    self.assertEqual(kwargs['run_command']('test'),{'ok':False,'error':'unsupported command'})
                    kwargs['owner_guard']()
                    config.pairing_is.assert_called_once_with('owner')

    async def test_persistent_live(self):
        from faceboard_muse.live import persistent_live
        for wake in (False,True):
            audio=Mock()
            detector=Mock()
            modules={'musegadget.voice_audio':Mock(LiveAudio=Mock(return_value=audio)),
                     'musegadget.wakeword_input':Mock(),
                     'musegadget.wakeword':Mock(WakeWordDetector=Mock(return_value=detector))}
            async def fake_listen(bridge, actual_audio, actual_detector, listener_type, invoke):
                self.assertIs(audio,actual_audio)
                await invoke('source',manual=True,on_ready=None)
            async def fake_warm(vm_id):
                await asyncio.sleep(60)
            with patch.dict(sys.modules,modules), patch('faceboard_muse.persistent.listen',new=AsyncMock(side_effect=fake_listen)),patch('faceboard_muse.live.live',new=AsyncMock()) as call,patch('faceboard_muse.live._warm_loop',side_effect=fake_warm) as warm:
                await persistent_live(Mock(),'vm',wake)
                warm.assert_called_once_with('vm')
                call.assert_awaited_once()
                self.assertTrue(call.await_args.kwargs['manual'])
                audio.close.assert_called_once()
                if wake:
                    detector.close.assert_called_once()
                else:
                    detector.close.assert_not_called()


    async def test_warm_cache_and_wake_timeout(self):
        live_mod._VM_CACHE.clear()
        config=Mock(VALID='valid')
        config.pairing_state.return_value=('valid',{'access_token':'fake','node_id':'node'})
        config.pairing_owner.return_value='owner'
        api=Mock(FETCH_TIMEOUT_S=1)
        api.fetch_vms_with_status.return_value=([{'vm_auth_token':'fake'}],200)
        api.vm_session_id.return_value='vm'
        package=types.ModuleType('musegadget')
        package.__version__='fake'; package.config=config; package.muse_api=api
        package.server_hosts=Mock(); package.tls=Mock()
        session=Mock()
        async def connect(stop):
            await stop.wait()
        session.run=AsyncMock(side_effect=connect)
        session.wait_transport_ready=AsyncMock()
        call=Mock(cleanup_error=None,cleanup_cancelled=False,
                  run=AsyncMock(return_value='no_speech'))
        voice=Mock(TRANSPORT_READY_TIMEOUT_S=1,VoiceCall=Mock(return_value=call))
        modules={'musegadget':package,
                 'musegadget.link_client':Mock(LinkSession=Mock(return_value=session)),
                 'musegadget.voice_audio':Mock(LiveAudio=Mock(return_value=Mock())),
                 'musegadget.voice_call':voice}
        with patch.dict(sys.modules,modules):
            with self.assertLogs(level='INFO') as logs:
                self.assertTrue(await warm_vm('vm'))
            self.assertTrue(any('event=vm_warm' in line for line in logs.output))
            self.assertEqual(api.fetch_vms_with_status.call_count,1)
            # Cached: a wake-word call does not refetch the VM and
            # keeps the 5s speech timeout; a no_speech result is logged.
            with self.assertLogs(level='INFO') as logs:
                result=await live(Mock(),'vm',audio=Mock(),source=Mock(preroll_bytes=1))
            self.assertEqual(result,'no_speech')
            self.assertEqual(api.fetch_vms_with_status.call_count,1)
            self.assertEqual(voice.VoiceCall.call_args.kwargs['speech_timeout'],5.0)
            self.assertTrue(any('event=ready' in line for line in logs.output))
            self.assertTrue(any('event=no_speech' in line for line in logs.output))
            # Expired cache refetches.
            owner,token,_=live_mod._VM_CACHE['vm']
            live_mod._VM_CACHE['vm']=(owner,token,0)
            self.assertTrue(await warm_vm('vm'))
            self.assertEqual(api.fetch_vms_with_status.call_count,2)
            # A different pairing owner does not reuse the cache.
            config.pairing_owner.return_value='other-owner'
            self.assertTrue(await warm_vm('vm'))
            self.assertEqual(api.fetch_vms_with_status.call_count,3)
            # Warm failure is best-effort, never raises.
            config.pairing_state.return_value=('invalid',{})
            with self.assertLogs(level='WARNING'):
                self.assertFalse(await warm_vm('vm'))

    async def test_warm_loop_repeats_until_cancelled(self):
        with patch('faceboard_muse.live.warm_vm',new=AsyncMock(return_value=True)) as warm:
            task=asyncio.create_task(_warm_loop('vm',interval=0.001))
            await asyncio.sleep(0.01)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertGreaterEqual(warm.await_count,2)
