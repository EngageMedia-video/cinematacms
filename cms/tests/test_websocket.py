from channels.layers import get_channel_layer
from channels.testing import WebsocketCommunicator
from channels_redis.core import RedisChannelLayer
from django.test import SimpleTestCase, override_settings

from cms import settings as production_settings
from cms.asgi import application


def communicator_from(origin):
    return WebsocketCommunicator(application, "/ws/ping/", headers=[(b"origin", origin)])


class PingConsumerTests(SimpleTestCase):
    async def test_ping_is_answered_with_pong(self):
        communicator = communicator_from(b"http://localhost")
        connected, _ = await communicator.connect()

        self.assertTrue(connected)
        await communicator.send_to(text_data="ping")
        self.assertEqual(await communicator.receive_from(), "pong")
        await communicator.disconnect()

    async def test_other_text_gets_no_answer(self):
        communicator = communicator_from(b"http://localhost")
        await communicator.connect()

        await communicator.send_to(text_data="hello")
        self.assertTrue(await communicator.receive_nothing())
        await communicator.disconnect()

    async def test_connection_from_another_site_is_refused(self):
        connected, _ = await communicator_from(b"https://attacker.example").connect()

        self.assertFalse(connected)


class ChannelLayerSettingsTests(SimpleTestCase):
    def test_production_channel_layer_is_the_redis_that_holds_the_cache(self):
        with override_settings(CHANNEL_LAYERS=production_settings.CHANNEL_LAYERS):
            layer = get_channel_layer()

        self.assertIsInstance(layer, RedisChannelLayer)
        self.assertEqual(layer.hosts, [{"address": production_settings.CACHES["default"]["LOCATION"]}])
