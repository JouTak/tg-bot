from telebot.handler_backends import BaseMiddleware

from source.db.repos.users import update_tg_username


class UsernameSyncMiddleware(BaseMiddleware):
    def __init__(self):
        self.update_types = ['message']

    def pre_process(self, message, data):
        user = message.from_user
        if user:
            update_tg_username(tg_id=user.id, username=user.username)

        return

    def post_process(self, message, data, exception):
        return