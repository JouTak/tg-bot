from telebot.handler_backends import BaseMiddleware

from source.app_logging import logger
from source.db.repos.users import update_tg_username


class UsernameSyncMiddleware(BaseMiddleware):
    def __init__(self):
        self.update_types = ['message', 'callback_query']

    def pre_process(self, update, data):
        user = getattr(update, 'from_user', None)
        if user:
            try:
                update_tg_username(tg_id=user.id, username=user.username)
            except Exception as e:
                logger.warning(f"Не удалось обновить tg_username для user_id={user.id}: {e}")

        return

    def post_process(self, update, data, exception):
        return
