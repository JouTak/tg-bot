import telebot
from source.config import BOT_TOKEN
from source.middlewares import UsernameSyncMiddleware

bot = telebot.TeleBot(BOT_TOKEN, use_class_middlewares=True)

bot.setup_middleware(UsernameSyncMiddleware())
