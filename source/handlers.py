from telebot.types import (InlineKeyboardMarkup, InlineKeyboardButton, WebAppInfo, ReactionTypeEmoji)

from source.app_logging import logger
from source.connections.bot_factory import bot
from source.connections.sender import send_message_limited
from source.db.repos.users import (
    get_login_by_tg_id, get_auth_login_by_tg_id, save_login_to_db, save_login_token,
    delete_login_token, get_token, get_nc_token, get_email_by_tg_id,
    save_timezone, clear_timezone_override, check_admin_by_tg_id
)
from source.db.repos.chats_config import (
    create_chat_config, delete_chat_config, get_chat_config,
    set_chat_mode, set_chat_enabled, set_target_boards, set_tag_topic,
    set_board_blacklist, set_default_topic, set_board_topic,
    initialize_known_tags_from_db,
)
from source.db.repos.tasks import save_task_to_db, get_tasks_from_users, save_task_comment, get_task_stat, upsert_task_stats
from source.db.repos.boards import save_board_topic
from source.connections.nextcloud_api import fetch_user_tasks, get_board_title
from source.config import COMMIT_HASH, WEB_APP_URL, OCS_BASE_URL, HEADERS

from requests import post
import re
from source.nc_calendar import get_calendar

def _parse_id_list(raw: str):
    return [int(value.strip()) for value in raw.split(",") if value.strip()]

def change_ping_on_nextcloud(message):
    text = message.text
    find_swap = re.findall(r'(?<!\w)@([a-zA-Z0-9_]+)', text)
    mapping = dict()
    tg_users = dict()
    for entity in message.entities or []:
        if entity.type == 'text_mention':
            username = entity.user.username
            tg_id = entity.user.id

            if username:
                tg_users[username.lower()] = tg_id

    for tg_user in find_swap:
        tg_id = tg_users.get(tg_user.lower())
        if tg_id is not None:
            cloud_user = get_login_by_tg_id(tg_id)
            if tg_user is not None:
                mapping[tg_user] = f"@{cloud_user}"

    return re.sub(r'(?<!\w)@([a-zA-Z0-9_]+)', lambda match: mapping.get(match.group(1), match.group(0)), text)


@bot.message_handler(commands=['start'])
def start_handler(message):
    chat_id = message.chat.id
    if message.chat.type != "private":
        send_message_limited(chat_id, "Эта команда может использоваться только в лс с ботом",
                             message_thread_id=message.message_thread_id)
        return
    else: #нужна кнопочка
        send_message_limited(chat_id, "Этот бот создан специально для организаторов клуба @ITMOcraft! Если ты у нас в команде, регистрируйся в боте через команду /register. \n\nИнтересует вступление в команду организаторов? Заполняй анкету: https://forms.yandex.ru/u/67773408068ff0452320c8b4!")

@bot.message_handler(commands=['register'])
def register_handler(message):
    """
    Обрабатывает команду /register.
    Запрашивает логин Nextcloud, если он ещё не сохранён.
    """
    chat_id = message.chat.id
    if message.chat.type != "private":
        send_message_limited(chat_id, "Эта команда может использоваться только в лс с ботом",
                             message_thread_id=message.message_thread_id)
        return
    if (get_login_by_tg_id(message.from_user.id) is None
            or get_auth_login_by_tg_id(message.from_user.id) is None
            or get_email_by_tg_id(message.from_user.id) is None
            or get_nc_token(message.from_user.id) is None):
        markup = InlineKeyboardMarkup()
        headers = {
            'User-Agent': '@ITMOcraftBOT',
            'Accept': 'application/json'
        }
        init_resp = post(WEB_APP_URL + "/index.php/login/v2", headers=headers)
        init_resp.raise_for_status()
        init_resp = init_resp.json()
        login_url = init_resp['login']
        poll_token = init_resp['poll']['token']

        delete_login_token(message.from_user.id)

        save_login_token(message.from_user.id, poll_token)
        web_app = WebAppInfo(login_url)
        btn = InlineKeyboardButton("Подключить Cloud", web_app=web_app)
        btn_url = InlineKeyboardButton("Подключить Cloud через браузер", url=login_url)
        btn_check = InlineKeyboardButton("Подтвердить вход ✅", callback_data=f"check")
        markup.add(btn)
        markup.add(btn_url)
        markup.add(btn_check)
        send_message_limited(chat_id, "Авторизуйтесь через клауд:", reply_markup=markup)
    else:
        send_message_limited(chat_id, "Ваш логин уже имеется в базе данных. "
                                      "Если его необходимо сменить - обратитесь к администратору.")


@bot.message_handler(commands=['mycards'])
def show_user_cards(message):
    """
    Обрабатывает команду /mycards.
    Отправляет пользователю список его активных карточек
    с кнопками перемещения между колонками.
    """
    logger.info("Поступила команда /mycards")
    chat_id = message.chat.id
    if message.chat.type != "private":
        send_message_limited(chat_id, "Эта команда может использоваться только в лс с ботом",
                             message_thread_id=message.message_thread_id)
        return
    saved_login = get_login_by_tg_id(chat_id)
    if not saved_login:
        send_message_limited(chat_id, "Сначала отправьте логин командой /start.")
        return
    login = saved_login
    send_message_limited(chat_id, "Ищу задачи...")
    tasks = get_tasks_from_users(login)

    for t in tasks:
        if t.get('done') is not None:
            continue

        kb = InlineKeyboardMarkup()
        if t.get('prev_stack_id') is not None:
            kb.add(InlineKeyboardButton(
                text=f"⬅ {t.get('prev_stack_title')}",
                callback_data=f"move:{t['board_id']}:{t['stack_id']}:{t['card_id']}:{t.get('prev_stack_id')}"
            ))
        if t.get('next_stack_id') is not None:
            kb.add(InlineKeyboardButton(
                text=f"➡ {t.get('next_stack_title')}",
                callback_data=f"move:{t['board_id']}:{t['stack_id']}:{t['card_id']}:{t.get('next_stack_id')}"
            ))
        msg = (
            f"{t['title']}\n"
            f"Board: {t['board_title']}\n"
            f"Column: {t['stack_title']}\n"
            f"Due: {t['duedate'] or '—'}\n"
            f"{t['description'] or '—'}"
        )
        send_message_limited(chat_id, msg, reply_markup=kb)

@bot.message_handler(commands=['calendar'], func=lambda msg: msg.chat.type == "private")
def calendar_handler_1(message):
    chat_id = message.chat.id
    user_id = message.from_user.id

    saved_login = get_login_by_tg_id(user_id)
    if not saved_login:
        send_message_limited(chat_id, "Команду могут использовать лишь члены команды ИТМОкрафт!")
        return

    events = get_calendar(user_id, 6)
    if events is None or events == []:
        send_message_limited(chat_id, "Ну это похоже ты не из нашей команды. Или нет ближайших событий.")
        return

    send_message_limited(chat_id, "События на неделю")
    for e in events:
        send_message_limited(chat_id, e[0], reply_markup=e[1])

@bot.message_handler(commands=['calendar_total'], func=lambda msg: msg.chat.type == "private")
def calendar_handler_2(message):
    chat_id = message.chat.id
    user_id = message.from_user.id

    saved_login = get_login_by_tg_id(user_id)
    if not saved_login:
        send_message_limited(chat_id, "Команду могут использовать лишь члены команды ИТМОкрафт!")
        return

    events = get_calendar(user_id, 7, all_events=True)
    if events is None or events == []:
        send_message_limited(chat_id, "Ну это похоже ты не из нашей команды. Или нет ближайших событий.")
        return

    send_message_limited(chat_id, "Все события на неделю")
    for e in events:
        send_message_limited(chat_id, e[0], reply_markup=e[1])

@bot.message_handler(commands=['calendar_today'], func=lambda msg: msg.chat.type == "private")
def calendar_handler_3(message):
    chat_id = message.chat.id
    user_id = message.from_user.id

    saved_login = get_login_by_tg_id(user_id)
    if not saved_login:
        send_message_limited(chat_id, "Команду могут использовать лишь члены команды ИТМОкрафт!")
        return

    events = get_calendar(user_id, 1)
    if events is None or events == []:
        send_message_limited(chat_id, "Нет ближайших событий.")
        return

    send_message_limited(chat_id, "События на этот день")
    for e in events:
        send_message_limited(chat_id, e[0], reply_markup=e[1])

@bot.message_handler(commands=['commit'])
def commit_handler(message):
    """
    Показывает текущий коммит или сообщает о локальном билде.
    Работает только в ЛС.
    """
    chat_id = message.chat.id
    if message.chat.type != "private":
        send_message_limited(
            chat_id,
            "Эта команда может использоваться только в лс с ботом",
            message_thread_id=message.message_thread_id,
        )
        return
    if COMMIT_HASH and COMMIT_HASH != "unknown":
        send_message_limited(chat_id, f"Текущий коммит: `{COMMIT_HASH}`")
    else:
        send_message_limited(chat_id, "Бот запущен на локальном билде")


@bot.message_handler(commands=['whereami'])
def whereami(m):
    """
    Команда /whereami.
    Показывает chat_id и message_thread_id.
    Используется для настройки.
    """
    is_admin = check_admin_by_tg_id(m.from_user.id)
    if not is_admin:
        return

    send_message_limited(
        m.chat.id,
        f"Ты находишься в чате с chat_id = {m.chat.id}\n"
        f"Это тема с message_thread_id = {m.message_thread_id}",
        message_thread_id=m.message_thread_id
    )


@bot.message_handler(commands=['setboardtopic'])
def set_board_topic_handler(message):
    """
    Привязывает Telegram-топик к доске Nextcloud.
    Нужно для отправки логов в правильную тему.
    """
    is_admin = check_admin_by_tg_id(message.from_user.id)
    if not is_admin:
        return

    chat_id = message.chat.id
    if message.chat.type != 'supergroup':
        send_message_limited(chat_id, "Эта команда работает только в группах с топиками.")
        return
    thread_id = getattr(message, 'message_thread_id', None)
    if not thread_id:
        send_message_limited(chat_id, "Команда должна вызываться из конкретного топика.")
        return
    parts = message.text.strip().split()
    if len(parts) < 2:
        send_message_limited(chat_id, "Используйте: /setboardtopic <номер_доски>",
                             message_thread_id=message.message_thread_id)
        return
    try:
        board_id = int(parts[1])
    except ValueError:
        send_message_limited(chat_id, "Номер доски должен быть числом.", message_thread_id=message.message_thread_id)
        return
    board_title = get_board_title(board_id)
    if board_title is None:
        send_message_limited(chat_id, "Номер доски не найден.", message_thread_id=message.message_thread_id)
        return
    save_board_topic(board_id, thread_id)
    send_message_limited(chat_id, f"Этот топик (ID {thread_id}) привязан к доске {board_title} (ID: {board_id})",
                         message_thread_id=message.message_thread_id)


@bot.message_handler(func=lambda msg: bool(getattr(msg, "text", "")) and not msg.text.startswith('/') and msg.reply_to_message and msg.chat.type != "private" and msg.reply_to_message.from_user.id == bot.get_me().id)
def reply_comments(message):
    chat_id = message.chat.id
    if (get_login_by_tg_id(message.from_user.id) is None) or (get_login_by_tg_id(message.from_user.id) is not None and get_nc_token(message.from_user.id) is None):
        send_message_limited(chat_id, "Бот хочет отправить ответ на эту карточку, однако не может, так как ты не зарегистрирован новым способом. Пожалуйста, зарегистрируй|мигрируй свой аккаунт командой /register в лс с ботом", message_thread_id=message.message_thread_id)
        return

    keyboard = message.reply_to_message.reply_markup
    if keyboard is None:
        return
    keyboard_url = keyboard.keyboard[0][0].url
    card_id = int(keyboard_url.split("card/")[1])
    username = (get_auth_login_by_tg_id(message.from_user.id)
                or get_login_by_tg_id(message.from_user.id))
    token = get_nc_token(message.from_user.id)
    header = {'OCS-APIRequest': 'true', 'Content-Type': 'application/json', 'Accept': 'application/json'}
    message_new_text = change_ping_on_nextcloud(message)
    comment = post(f"{OCS_BASE_URL}/deck/api/v1.0/cards/{card_id}/comments", headers=header, auth=(username, token), json={"message":message_new_text, "parentId": None})
    if comment.status_code == 404:
        return
    comment.raise_for_status()
    comment_info = comment.json()
    comment_id = comment_info.get('ocs', {}).get('data', {}).get('id')
    save_task_comment(card_id, comment_id)

    count_commnets_and_attachments = get_task_stat(card_id)
    upsert_task_stats(card_id, count_commnets_and_attachments[0] + 1, count_commnets_and_attachments[1])

    bot.set_message_reaction(chat_id, message.id, [ReactionTypeEmoji(emoji="🙏")], is_big=False)

@bot.message_handler(func=lambda msg: bool(getattr(msg, "text", "")) and not msg.text.startswith('/'))
def save_login(message):
    """
    DEPRECATED
    Сохраняет логин Nextcloud, отправленный пользователем в личные сообщения.
    """
    if message.chat.type != "private":
        return
    logger.info(f"Свободный текст в ЛС от user_id={message.from_user.id} "
                f"({message.from_user.username}):\n{message.text}")
    if get_login_by_tg_id(message.chat.id) is not None:
        return
    chat_id = message.chat.id
    #nc_login = message.text.strip()
    #save_login_to_db(chat_id, nc_login)
    send_message_limited(chat_id, f"Этот бот создан специально для организаторов клуба @ITMOcraft! Если ты у нас в команде, регистрируйся в боте через команду /register. \n\nИнтересует вступление в команду организаторов? Заполняй анкету: https://forms.yandex.ru/u/67773408068ff0452320c8b4!")


@bot.message_handler(commands=['timezone'], func=lambda msg: msg.chat.type == "private" and msg.text.startswith('/'))
def timezone_handler(message):
    chat_id = message.chat.id
    user_id = message.from_user.id

    command_data = message.text.split()
    if len(command_data) < 2:
        send_message_limited(
            chat_id,
            "Формат: /timezone <IANA timezone|auto>\n"
            "Примеры: /timezone Europe/Moscow, /timezone Europe/Warsaw, /timezone auto"
        )
        return
    try:
        timezone_name = command_data[1]
        if timezone_name.casefold() == "auto":
            clear_timezone_override(user_id)
            send_message_limited(chat_id, "Автоматическая timezone из Nextcloud снова включена.")
        else:
            save_timezone(user_id, timezone_name)
            send_message_limited(chat_id, f"Timezone изменена на {timezone_name}.")
    except ValueError:
        send_message_limited(chat_id, "Неизвестная IANA timezone. Пример: Europe/Moscow")
    except LookupError:
        send_message_limited(chat_id, "Сначала зарегистрируйтесь командой /register.")

@bot.message_handler(commands=['init'], func=lambda msg: msg.chat.type != "private" and msg.text.startswith('/'))
def init_group(message):
    is_admin = check_admin_by_tg_id(message.from_user.id)
    if not is_admin:
        return

    parts = (message.text or "").split()
    mode = parts[1].lower() if len(parts) > 1 else "boards"
    if mode not in {"boards", "tags"}:
        send_message_limited(message.chat.id, "Использование: /init boards|tags")
        return

    # Топик, из которого вызвана команда, автоматически становится общим.
    default_topic_id = getattr(message, "message_thread_id", None)
    existing_config = get_chat_config(message.chat.id)

    if existing_config is None:
        create_chat_config(
            message.chat.id,
            mode=mode,
            default_topic_id=default_topic_id,
        )
    else:
        # Повторный /init не должен стирать привязки топиков и blacklist.
        set_chat_mode(message.chat.id, mode)
        set_chat_enabled(message.chat.id, True)
        set_default_topic(message.chat.id, default_topic_id)

    extra_info = []
    if mode == "boards":
        # Снимок создаём только при первой регистрации или первом переходе
        # в boards. Повторный /init не должен делать новые теги известными.
        known_tags = (existing_config or {}).get("meta", {}).get("known_tag_ids")
        should_initialize_tags = existing_config is None or (
                existing_config.get("mode") != "boards" or known_tags is None
        )
        if should_initialize_tags:
            if initialize_known_tags_from_db(message.chat.id):
                config = get_chat_config(message.chat.id)
                count = len((config or {}).get("meta", {}).get("known_tag_ids", []))
                extra_info.append(f"Сохранён снимок существующих тегов: {count}.")
            else:
                extra_info.append("Не удалось сохранить снимок тегов; проверьте подключение к БД.")

    default_topic_text = (
        f"Общий топик: текущий (ID {default_topic_id})."
        if default_topic_id is not None
        else "Общий топик: основная тема группы."
    )
    response = (
            f"Беседа зарегистрирована. Режим: <b>{mode}</b>.\n"
            f"{default_topic_text}\n"
            + ("\n".join(extra_info) + "\n" if extra_info else "")
    )
    send_message_limited(
        message.chat.id,
        response,
        message_thread_id=default_topic_id,
    )

@bot.message_handler(commands=["chatboards"], func=lambda msg: msg.chat.type != "private" and msg.text.startswith('/'))
def chat_boards_handler(message):
    is_admin = check_admin_by_tg_id(message.from_user.id)
    if not is_admin:
        return
    parts = (message.text or "").split(maxsplit=1)
    default_topic_id = getattr(message, "message_thread_id", None)
    if len(parts) != 2:
        send_message_limited(message.chat.id, "Использование: /chatboards <board_id>[,<board_id>]", message_thread_id=default_topic_id)
        return
    try:
        board_ids = _parse_id_list(parts[1])
        if not board_ids or len(board_ids) > 2:
            raise ValueError
    except ValueError:
        send_message_limited(message.chat.id, "Укажите одну или две доски через запятую.", message_thread_id=default_topic_id)
        return
    if not set_target_boards(message.chat.id, board_ids):
        send_message_limited(message.chat.id, "Сначала зарегистрируйте беседу: /init boards|tags", message_thread_id=default_topic_id)
        return
    send_message_limited(message.chat.id, f"Для режима tags установлены доски: {', '.join(map(str, board_ids))}.", message_thread_id=default_topic_id)

@bot.message_handler(commands=["chattag"], func=lambda msg: msg.chat.type != "private" and msg.text.startswith('/'))
def chat_tag_handler(message):
    is_admin = check_admin_by_tg_id(message.from_user.id)
    if not is_admin:
        return
    parts = (message.text or "").split()
    thread_id = getattr(message, "message_thread_id", None)
    if len(parts) != 2 or thread_id is None:
        send_message_limited(message.chat.id, "Вызовите /chattag <tag_id> внутри нужного топика.", message_thread_id=thread_id)
        return
    try:
        tag_id = int(parts[1])
    except ValueError:
        send_message_limited(message.chat.id, "tag_id должен быть числом.", message_thread_id=thread_id)
        return
    if not set_tag_topic(message.chat.id, tag_id, thread_id):
        send_message_limited(message.chat.id, "Сначала зарегистрируйте беседу: /init boards|tags", message_thread_id=thread_id)
        return
    send_message_limited(message.chat.id, f"Тег {tag_id} привязан к этому топику.", message_thread_id=thread_id)

@bot.message_handler(commands=["chatboardtopic"])
def chat_board_topic_handler(message):
    is_admin = check_admin_by_tg_id(message.from_user.id)
    if not is_admin:
        return
    parts = (message.text or "").split()
    thread_id = getattr(message, "message_thread_id", None)
    if len(parts) != 2 or thread_id is None:
        send_message_limited(message.chat.id, "Вызовите /chatboardtopic <board_id> внутри нужного топика.", message_thread_id=thread_id)
        return
    try:
        board_id = int(parts[1])
    except ValueError:
        send_message_limited(message.chat.id, "board_id должен быть числом.", message_thread_id=thread_id)
        return
    if not set_board_topic(message.chat.id, board_id, thread_id):
        send_message_limited(message.chat.id, "Сначала зарегистрируйте беседу: /init boards|tags", message_thread_id=thread_id)
        return
    send_message_limited(message.chat.id, f"Доска {board_id} привязана к этому топику.", message_thread_id=thread_id)

@bot.message_handler(commands=["chatblacklist"], func=lambda msg: msg.chat.type != "private" and msg.text.startswith('/'))
def chat_blacklist_handler(message):
    is_admin = check_admin_by_tg_id(message.from_user.id)
    if not is_admin:
        return
    parts = (message.text or "").split(maxsplit=1)
    thread_id = getattr(message, "message_thread_id", None)
    try:
        board_ids = _parse_id_list(parts[1]) if len(parts) == 2 else []
    except ValueError:
        send_message_limited(message.chat.id, "Использование: /chatblacklist <board_id>[,<board_id>]", message_thread_id=thread_id)
        return
    if not set_board_blacklist(message.chat.id, board_ids):
        send_message_limited(message.chat.id, "Сначала зарегистрируйте беседу: /init boards|tags", message_thread_id=thread_id)
        return
    send_message_limited(message.chat.id, "Blacklist досок обновлён: " + (", ".join(map(str, board_ids)) or "пусто"), message_thread_id=thread_id)

@bot.message_handler(commands=["chatdisable", "chatenable"], func=lambda msg: msg.chat.type != "private" and msg.text.startswith('/'))
def chat_enabled_handler(message):
    is_admin = check_admin_by_tg_id(message.from_user.id)
    if not is_admin:
        return
    enabled = (message.text or "").split()[0].split("@", 1)[0].lstrip("/") == "chatenable"
    thread_id = getattr(message, "message_thread_id", None)
    if not set_chat_enabled(message.chat.id, enabled):
        send_message_limited(message.chat.id, "Сначала зарегистрируйте беседу: /init boards|tags", message_thread_id=thread_id)
        return
    send_message_limited(message.chat.id, "Уведомления для беседы " + ("включены." if enabled else "отключены."), message_thread_id=thread_id)