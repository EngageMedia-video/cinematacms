from unittest import mock

from channels.layers import get_channel_layer
from channels.testing import HttpCommunicator, WebsocketCommunicator
from channels_redis.core import RedisChannelLayer
from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TransactionTestCase, override_settings

from cms import settings as production_settings
from cms.asgi import application
from cms.consumers import PingConsumer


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


class AsgiApplicationTests(SimpleTestCase):
    async def test_http_request_is_not_served(self):
        # gunicorn serves every page; this process serves WebSockets only.
        with self.assertRaisesMessage(  # pyright: ignore[reportOptionalContextManager]
            ValueError, "No application configured for scope type 'http'"
        ):
            await HttpCommunicator(application, "GET", "/").get_response()


# Sessions live in the cache, which is Redis in production. Channels closes the
# database connection around each query, which a TestCase transaction cannot survive.
@override_settings(CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}})
class SessionAuthenticationTests(TransactionTestCase):
    async def connected_user(self, cookie):
        users = []
        connect = PingConsumer.connect

        async def record_user(consumer):
            users.append(consumer.scope["user"])
            await connect(consumer)

        communicator = WebsocketCommunicator(
            application, "/ws/ping/", headers=[(b"origin", b"http://localhost"), (b"cookie", cookie)]
        )
        with mock.patch.object(PingConsumer, "connect", record_user):
            connected, _ = await communicator.connect()
            await communicator.disconnect()

        self.assertTrue(connected)
        (user,) = users
        return user

    async def test_signed_in_session_is_the_connection_user(self):
        member = await get_user_model().objects.acreate(username="member", email="member@example.org")
        await self.async_client.aforce_login(member)
        session_id = self.async_client.cookies[settings.SESSION_COOKIE_NAME].value

        user = await self.connected_user(f"{settings.SESSION_COOKIE_NAME}={session_id}".encode())

        self.assertEqual(user.pk, member.pk)

    async def test_connection_without_a_session_is_anonymous(self):
        user = await self.connected_user(b"")

        self.assertTrue(user.is_anonymous)


class ChannelLayerSettingsTests(SimpleTestCase):
    def test_production_channel_layer_is_the_redis_that_holds_the_cache(self):
        with override_settings(CHANNEL_LAYERS=production_settings.CHANNEL_LAYERS):
            layer = get_channel_layer()

        self.assertIsInstance(layer, RedisChannelLayer)
        hosts = layer.hosts  # pyright: ignore[reportAttributeAccessIssue, reportOptionalMemberAccess]
        self.assertEqual(hosts, [{"address": production_settings.CACHES["default"]["LOCATION"]}])
