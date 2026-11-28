import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import bot


class StartMenuTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.config = {
            "texts": {"welcome": "Welcome"},
            "menu": [
                {"id": "shop", "name": "Shop", "type": "web_app", "visible": True},
                {"id": "support", "name": "Support", "type": "service", "visible": True},
            ],
        }

    async def _start(self, chat_type):
        update = MagicMock()
        update.effective_user.id = 123
        update.effective_chat.type = chat_type
        update.message.reply_text = AsyncMock()

        with patch.object(bot, "global_config", self.config), patch.object(
            bot, "db_is_user_banned", return_value=False
        ), patch.object(
            bot, "get_webapp_url", return_value="https://example.com/webapp.html"
        ) as get_webapp_url:
            await bot.start(update, MagicMock())

        return update.message.reply_text.call_args, get_webapp_url

    async def test_group_start_omits_web_app_button(self):
        call, get_webapp_url = await self._start("group")
        markup = call.kwargs["reply_markup"]
        buttons = [button for row in markup.inline_keyboard for button in row]

        get_webapp_url.assert_not_called()
        self.assertEqual(len(buttons), 1)
        self.assertEqual(buttons[0].callback_data, "support")
        self.assertIsNone(buttons[0].web_app)
        self.assertIn("private chat", call.args[0])

    async def test_private_start_keeps_web_app_button(self):
        call, get_webapp_url = await self._start("private")
        markup = call.kwargs["reply_markup"]
        buttons = [button for row in markup.inline_keyboard for button in row]

        get_webapp_url.assert_called_once_with(123)
        self.assertEqual(len(buttons), 2)
        self.assertIsNotNone(buttons[0].web_app)

    async def test_command_scopes_show_all_commands_to_admins_only(self):
        app = MagicMock()
        app.bot.delete_my_commands = AsyncMock()
        app.bot.set_my_commands = AsyncMock()
        with patch.object(bot, "ADMIN_IDS", [123]), patch.object(
            bot, "SUPPORT_GROUP_ID", -100123
        ):
            await bot.set_commands(app)

        calls_by_scope = {
            type(call.kwargs["scope"]): call
            for call in app.bot.set_my_commands.call_args_list
        }
        private_call = calls_by_scope[bot.BotCommandScopeAllPrivateChats]
        user_commands = {command.command for command in private_call.args[0]}
        self.assertIn("start", user_commands)
        self.assertIn("review", user_commands)
        self.assertNotIn("checkstock", user_commands)
        self.assertNotIn("stockchanges", user_commands)

        admin_private_call = next(
            call
            for call in app.bot.set_my_commands.call_args_list
            if isinstance(call.kwargs["scope"], bot.BotCommandScopeChat)
        )
        admin_commands = {command.command for command in admin_private_call.args[0]}
        self.assertEqual(
            admin_commands,
            {
                "start", "menu", "mytickets", "close", "review", "refer",
                "myreferrals", "redeempoints", "help", "checkstock",
                "stockchanges", "reply", "settings", "appsettings", "status",
                "ticketstatus", "ticketinfo", "done", "cancel", "block",
                "unblock", "ping", "listreferrals",
            },
        )


if __name__ == "__main__":
    unittest.main()
