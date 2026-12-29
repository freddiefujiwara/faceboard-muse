import asyncio
import struct
import unittest
from unittest.mock import Mock

from faceboard_muse.avatar import AvatarBridge, PlaybackOutput, output_for


class TestAvatar(unittest.IsolatedAsyncioTestCase):
    async def test_bridge(self):
        client=Mock()
        b=AvatarBridge(client,{'schema':2})
        b.update('hello')
        b.set_speaking(True)
        b.set_speaking(True)
        self.assertEqual(b.publication()[1],({'caption':'hello','avatar':{'schema':2}},))
        b.close()
        await b.run()
        client.patch.assert_called_once_with({'caption':None,'avatar':None})

    async def test_playback(self):
        audio=Mock(output_latency=.01)
        audio.write.return_value=48
        bridge=AvatarBridge(Mock(),{'schema':2})
        output=output_for(bridge,audio)
        self.assertIsInstance(output,PlaybackOutput)
        self.assertEqual(output.output_latency,.01)
        self.assertEqual(output.write(b''),48)
        self.assertFalse(bridge.speaking)
        output.write(struct.pack('<h',50))
        self.assertFalse(bridge.speaking)
        output.write(struct.pack('<h',400))
        self.assertTrue(bridge.speaking)
        previous=output.timer
        output.write(struct.pack('<h',-400))
        self.assertTrue(previous.cancelled())
        for _ in range(100):
            if not bridge.speaking:
                break
            await asyncio.sleep(.001)
        self.assertFalse(bridge.speaking)
        output.write(struct.pack('<h',400))
        output.flush()
        self.assertFalse(bridge.speaking)
        audio.flush.assert_called_once()
        output.finish()
        self.assertIs(output_for(Mock(),audio),audio)
