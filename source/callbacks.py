from concurrent.futures import ThreadPoolExecutor

import requests
from requests.auth import HTTPBasicAuth
from telebot.apihelper import ApiTelegramException
from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton
from source.connections.bot_factory import bot
from source.app_logging import logger
from source.db.repos.users import (
    NEXTCLOUD_FIELD_MISSING, get_token, save_login_to_db_with_token,
    get_auth_login_by_tg_id, get_email_by_tg_id,
)
from source.config import BASE_URL, USERNAME, PASSWORD, HEADERS, WEB_APP_URL
from source.connections.sender import send_message_limited, edit_message_limited
from source.nc_calendar import update_event_partstat, msg_design_from_button
from source.db.repos.caldav_calendar import get_name_by_id

@bot.callback_query_handler(func=lambda call: call.data.startswith("move:"))
def handle_card_move(call):
    """
    Перемещение карточки из одной колонки в другую
    """
    _, board_id, current_stack_id, card_id, new_stack_id = call.data.split(":")
    board_id = int(board_id)
    current_stack_id = int(current_stack_id)
    card_id = int(card_id)
    new_stack_id = int(new_stack_id)
    all_stacks_resp = requests.get(f"{BASE_URL}/boards/{board_id}/stacks?details=true", headers=HEADERS,
                                   auth=HTTPBasicAuth(USERNAME, PASSWORD))
    all_stacks_resp.raise_for_status()
    all_stacks = sorted(all_stacks_resp.json(), key=lambda s: s['order'])
    new_stack_data = next(s for s in all_stacks if s['id'] == new_stack_id)
    position = len(new_stack_data.get("cards", []))
    reorder_url = f"{BASE_URL}/boards/{board_id}/stacks/{new_stack_id}/cards/{card_id}/reorder"
    payload = {"stackId": new_stack_id, "order": position}
    move_resp = requests.put(reorder_url, headers=HEADERS, auth=HTTPBasicAuth(USERNAME, PASSWORD), json=payload)
    if move_resp.status_code not in (200, 204):
        bot.answer_callback_query(call.id, f"Ошибка API ({move_resp.status_code})")
        return
    updated_stacks_resp = requests.get(f"{BASE_URL}/boards/{board_id}/stacks?details=true", headers=HEADERS,
                                       auth=HTTPBasicAuth(USERNAME, PASSWORD))
    updated_stacks_resp.raise_for_status()
    updated_stacks = sorted(updated_stacks_resp.json(), key=lambda s: s['order'])
    new_idx = next(idx for idx, s in enumerate(updated_stacks) if s['id'] == new_stack_id)
    new_kb = InlineKeyboardMarkup()
    if new_idx > 0:
        prev_stack = updated_stacks[new_idx - 1]
        new_kb.add(InlineKeyboardButton(
            text=f"⬅ {prev_stack['title']}",
            callback_data=f"move:{board_id}:{new_stack_id}:{card_id}:{prev_stack['id']}"
        ))
    if new_idx < len(updated_stacks) - 1:
        next_stack = updated_stacks[new_idx + 1]
        new_kb.add(InlineKeyboardButton(
            text=f"➡ {next_stack['title']}",
            callback_data=f"move:{board_id}:{new_stack_id}:{card_id}:{next_stack['id']}"
        ))
    bot.answer_callback_query(call.id, "Перемещено")
    bot.edit_message_reply_markup(chat_id=call.message.chat.id, message_id=call.message.message_id, reply_markup=new_kb)

@bot.callback_query_handler(func=lambda call: call.data == "check")
def check_login(call):
    poll_token = get_token(call.from_user.id)
    endpoint = WEB_APP_URL + "/login/v2/poll"
    headers = {
        'User-Agent': 'ITMOCraftBot',
        'Accept': 'application/json'
    }
    try:
        response = requests.post(endpoint, data={'token': poll_token}, headers=headers)
        response.raise_for_status()
        if response.status_code == 404:
            bot.answer_callback_query(call.id, "Вы еще не подтвердили вход в браузере!", show_alert=True)
        elif response.status_code == 200:
            auth_data = response.json()
            nc_auth_login = auth_data['loginName']
            nc_token = auth_data['appPassword']
            headers_get_info = {
                'OCS-APIRequest': 'true',
                'Accept': 'application/json'
            }
            user_url = WEB_APP_URL + "/ocs/v2.php/cloud/user"

            user_response = requests.get(
                user_url,
                auth=(nc_auth_login, nc_token),
                headers=headers_get_info
            )

            user_response.raise_for_status()

            data = user_response.json().get("ocs", {}).get("data", {})
            email = data["email"] if "email" in data else NEXTCLOUD_FIELD_MISSING
            timezone_value = data["timezone"] if "timezone" in data else NEXTCLOUD_FIELD_MISSING
            nc_login = data.get("id", nc_auth_login)
            save_login_to_db_with_token(
                call.from_user.id,
                nc_login,
                nc_auth_login,
                email,
                nc_token,
                timezone_value,
                tg_username=call.from_user.username,
            )
            edit_message_limited(call.message.chat.id,
                                 call.message.message_id,
                                 f"✅ Успешно! Аккаунт {nc_login} привязан.")
            bot.answer_callback_query(call.id, f"✅ Успешно! Аккаунт {nc_login} привязан.")

        else:
            bot.answer_callback_query(call.id, "Произошла ошибка или срок действия ссылки истек.", show_alert=True)

    except Exception as e:
        bot.answer_callback_query(call.id, "Произошла ошибка или срок действия ссылки истек.", show_alert=True)


# Nextcloud fans out each reply to the other attendees. Concurrent updates
# can overwrite each other while the organizer's copy is still being saved.
_rsvp_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix='caldav-rsvp')


@bot.callback_query_handler(func=lambda call: call.data.startswith('c_'))
def handle_rsvp(call):
    parts = call.data.split('_', 4)
    if len(parts) < 5:
        return

    action = parts[1]  # ACCEPTED, DECLINED, TENTATIVE
    short_id = parts[2]
    # Older buttons used this field for the previous PARTSTAT.
    occurrence = None if parts[3] in ('ACCEPTED', 'DECLINED', 'TENTATIVE', 'NEEDS-ACTION') else parts[3]
    msg_type = int(parts[4]) # 1 2

    if not short_id:
        return

    user_email = get_email_by_tg_id(call.from_user.id)

    if not user_email:
        bot.answer_callback_query(call.id, "Не удалось найти ваш email в системе.")
        return

    if not get_auth_login_by_tg_id(call.from_user.id):
        bot.answer_callback_query(
            call.id,
            "Для ответов на события нужно обновить авторизацию в Cloud. "
            "Выполните команду /register.",
            show_alert=True,
        )
        return

    try:
        bot.answer_callback_query(call.id, "Проверяю ответ…")
    except ApiTelegramException as exc:
        if 'query is too old' not in exc.description:
            raise
    _rsvp_worker.submit(_finish_rsvp, call, short_id, user_email, action, occurrence, msg_type)


def _finish_rsvp(call, short_id, user_email, action, occurrence, msg_type):
    try:
        success = update_event_partstat(short_id, user_email, action, occurrence)
        res, stat = msg_design_from_button(short_id, call.from_user.id, msg_type, occurrence)
        if not res:
            send_message_limited(call.message.chat.id, "Не удалось обновить список участников. Нажмите 🔄.")
            return
        if not success or stat != action:
            res = "⚠️ Не удалось подтвердить ответ у организатора. Проверьте статус и повторите попытку.<br>\n" + res
            if stat == action:
                stat = None
        markup = call.message.reply_markup
        for row in markup.keyboard:
            for button in row:
                btn_parts = button.callback_data.split('_')
                btn_action = btn_parts[1]

                if btn_action == stat and stat == "ACCEPTED":
                    button.style = "success"
                elif btn_action == stat and stat == "DECLINED":
                    button.style = "danger"
                else:
                    button.style = None

        edit_message_limited(
            chat_id=call.message.chat.id,
            message_id=call.message.message_id,
            text=res,
            reply_markup=markup
        )
    except Exception:
        logger.exception(f"CALDAV: ошибка обработки RSVP {short_id}")

@bot.callback_query_handler(func=lambda call: call.data.startswith('update_'))
def handle_cal(call):
    parts = call.data.split('_', 3)
    if len(parts) not in (3, 4):
        return

    short_id = parts[1]
    occurrence = parts[2] if len(parts) == 4 else None
    msg_type = int(parts[-1])

    bot.answer_callback_query(call.id, "Обновляю список участников…")
    res, stat = msg_design_from_button(short_id, call.from_user.id, msg_type, occurrence)
    if not res:
        return

    markup = call.message.reply_markup
    for row in markup.keyboard:
        for button in row:
            btn_parts = button.callback_data.split('_')
            btn_action = btn_parts[1]

            if btn_action == stat and stat == "ACCEPTED":
                button.style = "success"
            elif btn_action == stat and stat == "DECLINED":
                button.style = "danger"
            else:
                button.style = None

        edit_message_limited(
            chat_id=call.message.chat.id,
            message_id=call.message.message_id,
            text=res,
            reply_markup=markup
        )
