import asyncio
import contextlib
import io
import runpy
import sys
import unittest
from unittest.mock import AsyncMock, Mock, patch
from faceboard_muse.cli import run, main


class TestCLI(unittest.TestCase):
    def test_main(self):
        with patch('faceboard_muse.cli.run', new=AsyncMock()) as run_mock:
            self.assertEqual(main(['--demo']),0)
            run_mock.assert_awaited_once()
        with patch('faceboard_muse.cli.run', new=AsyncMock(side_effect=KeyboardInterrupt)):
            self.assertEqual(main(['--demo']),130)
        with patch('faceboard_muse.cli.run', new=AsyncMock(side_effect=asyncio.CancelledError)):
            self.assertEqual(main(['--demo']),130)
        with patch('faceboard_muse.cli.run', new=AsyncMock(side_effect=RuntimeError)), contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as ctx:
                main(['--demo'])
            self.assertEqual(ctx.exception.code,1)

    def test_invalid_avatar(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            main(['--demo','--avatar-board','file'])

    def test_invalid_wake(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            main(['--demo','--wake-word'])
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            main(['--demo','--persistent','--wake-word'])

    def test_module(self):
        with patch('faceboard_muse.cli.main', return_value=0), self.assertRaises(SystemExit):
            runpy.run_module('faceboard_muse.__main__',run_name='__main__')


class TestRun(unittest.IsolatedAsyncioTestCase):
    async def test_demo(self):
        with patch('faceboard_muse.cli.FaceboardClient') as client:
            await run(Mock(demo=True,persistent=False,port=2525))
            client.return_value.set_caption.assert_called_once_with('こんにちは、Faceboardです。')

    async def test_live(self):
        with patch('faceboard_muse.cli.FaceboardClient') as client, patch('faceboard_muse.live.live',new=AsyncMock()) as live:
            await run(Mock(demo=False,persistent=False,port=2525,vm_id='vm'))
            live.assert_awaited_once()
            client.return_value.set_caption.assert_called_once_with('')

    async def test_persistent(self):
        with patch('faceboard_muse.persistent.OverlayClient') as client, patch('faceboard_muse.live.persistent_live',new=AsyncMock()) as live:
            await run(Mock(demo=False,persistent=True,avatar_board=None,wake_word=True,port=2525,vm_id='vm'))
            live.assert_awaited_once()
            client.return_value.set_caption.assert_called_once_with('')

    async def test_avatar(self):
        from unittest.mock import mock_open
        with patch('faceboard_muse.persistent.OverlayClient') as client, patch('pathlib.Path.read_text',return_value='{"schema":2}'),patch('faceboard_muse.live.persistent_live',new=AsyncMock()) as live:
            await run(Mock(demo=False,persistent=True,avatar_board='example',wake_word=True,port=2525,vm_id='vm'))
            live.assert_awaited_once()
            client.return_value.patch.assert_called_once_with({'caption':None,'avatar':None})

    async def test_signal_unavailable(self):
        with patch('faceboard_muse.persistent.OverlayClient'),patch('faceboard_muse.live.persistent_live',new=AsyncMock()),patch.object(asyncio.get_running_loop(),'add_signal_handler',side_effect=NotImplementedError):
            await run(Mock(demo=False,persistent=True,avatar_board=None,wake_word=False,port=2525,vm_id='vm'))


class TestRelayUnavailable(unittest.IsolatedAsyncioTestCase):
    async def test_relay_bind_failure_falls_back(self):
        relay = Mock()
        relay.listen.side_effect = OSError('in use')
        with patch('faceboard_muse.persistent.OverlayClient') as client, \
                patch('faceboard_muse.relay.LocalRelay', return_value=relay), \
                patch('faceboard_muse.live.persistent_live', new=AsyncMock()):
            await run(Mock(demo=False, persistent=True, avatar_board=None,
                           wake_word=False, port=2525, vm_id='vm'))
            self.assertIsNone(client.call_args.kwargs['relay'])
