from types import SimpleNamespace

import pytest

from app.config import Settings
from app.pilot import PilotError, validate_configuration, verify_telegram


def test_pilot_configuration_requires_a_real_origin_and_private_scope():
    values = dict(app_env="production", bot_mode="polling", bot_token="test-secret",
                  bot_username="ParFlowPilotBot", session_secret="x" * 40, pilot_chat_id=-1001234)
    settings = Settings(_env_file=None, **values, public_url="https://rehearsal.example.com")
    validate_configuration(settings)
    assert settings.allows_chat(-1001234)
    assert not settings.allows_chat(-1001235)
    with pytest.raises(PilotError, match="real HTTPS origin"):
        validate_configuration(Settings(_env_file=None, **values, public_url="https://parflow.example.invalid"))
    with pytest.raises(PilotError, match="numeric ID"):
        validate_configuration(Settings(_env_file=None, **{**values, "pilot_chat_id": -1},
                                        public_url="https://rehearsal.example.com"))


def test_telegram_preflight_checks_admin_status_without_sending_messages():
    import asyncio

    class ReadOnlyBot:
        async def get_me(self):
            return SimpleNamespace(id=4, username="ParFlowPilotBot")

        async def get_chat(self, id_):
            return SimpleNamespace(id=id_, type="supergroup", username=None)

        async def get_chat_member(self, chat_id, user_id):
            assert (chat_id, user_id) == (-1001234, 4)
            return SimpleNamespace(status=self.role)

        async def get_webhook_info(self):
            return SimpleNamespace(url="")

    config = SimpleNamespace(bot_username="parflowpilotbot", pilot_chat_id=-1001234,
                             public_url="https://rehearsal.example.com", bot_mode="polling")
    bot = ReadOnlyBot()
    bot.role = "member"
    with pytest.raises(PilotError, match="administrator"):
        asyncio.run(verify_telegram(bot, config))
    bot.role = "administrator"
    asyncio.run(verify_telegram(bot, config))
