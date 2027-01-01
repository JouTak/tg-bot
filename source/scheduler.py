import time
import re
import difflib
import traceback
from datetime import datetime, timezone, timedelta
from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton

from source.config import POLL_INTERVAL, EXCLUDED_CARD_IDS, ARCHIVE_AFTER_DAYS
from source.connections.sender import send_message_limited
from source.connections.nextcloud_api import fetch_all_tasks, in_done_stack, archive_card, get_url_attachment
from source.db.repos.users import get_user_map, get_timezone
from source.db.repos.tasks import (
    get_saved_tasks, save_task_to_db, update_task_in_db,
    get_task_assignees, save_task_assignee, delete_task_assignee,
    get_task_stats_map, upsert_task_stats,
    get_task_labels, save_task_label, delete_task_label,
    get_task_attachments, save_task_attachment, delete_task_attachment,
    get_task_comments, save_task_comment, delete_task_comment,
    delete_task_full
)
from source.app_logging import logger, is_debug
from source.logging_service import send_log
from source.links import card_url
from source.escaping import sanitize, user_block, user_block_q, code_text, escape_html

def format_to_timezone(dt: datetime, tz) -> str:
    """Преобразует datetime в timezone пользователя."""
    if not isinstance(dt, datetime):
        return str(dt)

    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)

    return dt.astimezone(tz).strftime("%y-%m-%d %H:%M")

_MENTION_RE = re.compile(r'(?<![\w])@([a-zA-Z0-9_](?:[a-zA-Z0-9_.-]*[a-zA-Z0-9_])?)')
_HTML_TAG_RE = re.compile(r'(<[^>]+>)')
_SKIP_TAGS = {'a', 'code', 'pre'}
_CODE_SPAN_RE = re.compile(r'(```[\s\S]*?```|`[^`\n]+`)')


def change_ping_on_tg(text: str, login_map: dict = None) -> str:
    """
    Заменяет упоминания Nextcloud-пользователей
    на Telegram-упоминания, не трогая HTML-теги, ссылки и код.
    Незарегистрированные пользователи остаются без изменений.
    """
    if not text:
        return text

    if login_map is None:
        login_map = get_user_map()

    normalized_map = {
        login.lower(): tg_id
        for login, tg_id in login_map.items()
        if login and tg_id is not None
    }

    def replace_mention(match):
        cloud_login = match.group(1)
        tg_id = normalized_map.get(cloud_login.lower())

        if tg_id is None:
            return match.group(0)

        return f'<a href="tg://user?id={tg_id}">@{cloud_login}</a>'

    def replace_plain_text(segment: str) -> str:
        parts = _CODE_SPAN_RE.split(segment)
        for idx in range(0, len(parts), 2):
            parts[idx] = _MENTION_RE.sub(replace_mention, parts[idx])
        return ''.join(parts)

    result = []
    skip_stack = []
    for part in _HTML_TAG_RE.split(text):
        if not part:
            continue
        if part.startswith('<') and part.endswith('>'):
            tag_match = re.match(r'^<\s*(/?)\s*([a-zA-Z0-9]+)\b', part)
            if tag_match:
                is_close, tag_name = tag_match.group(1) == '/', tag_match.group(2).lower()
                if tag_name in _SKIP_TAGS:
                    if is_close:
                        if tag_name in skip_stack:
                            skip_stack.remove(tag_name)
                    elif not part.rstrip().endswith('/>'):
                        skip_stack.append(tag_name)
            result.append(part)
        elif skip_stack:
            result.append(part)
        else:
            result.append(replace_plain_text(part))

    return ''.join(result)


def change_description(old_description, new_description):
    """
    Показывает изменённые строки описания в цитатах.
    Блоки кода сравниваются целиком, чтобы сохранить язык и отступы.
    """
    def parts(description):
        result = []
        code = []
        for line in str(description or '').splitlines():
            if code:
                code.append(line)
                if line.strip() == '```':
                    result.append('\n'.join(code))
                    code = []
            elif line.lstrip().startswith('```'):
                code = [line]
            else:
                result.append(line)
        if code:
            result.append('\n'.join(code))
        return result

    old_parts = parts(old_description)
    new_parts = parts(new_description)
    diff = difflib.SequenceMatcher(a=old_parts, b=new_parts, autojunk=False)
    hunks = []
    hunk = None

    for tag, old_start, old_end, new_start, new_end in diff.get_opcodes():
        if tag == 'equal':
            if hunk and all(not part.strip() for part in old_parts[old_start:old_end]):
                hunk[1], hunk[3] = old_end, new_end
            elif hunk:
                hunks.append(hunk)
                hunk = None
        elif hunk:
            hunk[1], hunk[3] = old_end, new_end
        else:
            hunk = [old_start, old_end, new_start, new_end]

    if hunk:
        hunks.append(hunk)

    added_quotes = []
    removed_quotes = []
    for old_start, old_end, new_start, new_end in hunks:
        removed = '\n'.join(old_parts[old_start:old_end])
        added = '\n'.join(new_parts[new_start:new_end])
        if added.strip():
            added_quotes.append(f"<blockquote expandable>{user_block_q(added)}<cite>добавлено</cite></blockquote>")
        if removed.strip():
            removed_quotes.append(f"<blockquote expandable>{user_block_q(removed)}<cite>удалено</cite></blockquote>")

    return '<br>\n'.join(added_quotes + removed_quotes)


def _should_notify(card_id: int) -> bool:
    """Возвращает True, если по карточке можно отправлять уведомления."""
    return card_id not in EXCLUDED_CARD_IDS


def _to_hashtag(text: str) -> str | None:
    """
    Преобразует строку в хештег:
    - Добавляет '#' в начале
    - Убирает все запрещённые символы (оставляет буквы, цифры, подчёркивания)
    - Объединяет слова без пробелов
    """

    clean_text = re.sub(r'[^a-zA-Z0-9а-яА-Я_]', '', text)

    if not clean_text:
        return None

    return f'#{clean_text}'


def poll_new_tasks():
    """
    Фоновый процесс:
    - получает все задачи из Nextcloud
    - сравнивает с БД
    - определяет новые и изменённые карточки
    - отправляет уведомления (кроме исключённых)
    - обновляет статистику комментариев и вложений
    - архивирует карточки, готовые более ARCHIVE_AFTER_DAYS дней
    """
    logger.info(f"CLOUD: Запускается фоновый опрос задач, частота: {POLL_INTERVAL} секунд!")
    MSK = timezone(timedelta(hours=3))
    archive_threshold = timedelta(days=ARCHIVE_AFTER_DAYS)
    while True:
        try:
            logger.info(f"CLOUD: Начинается плановое получение задач")
            changes_flag = False
            login_map = get_user_map()
            all_cards = fetch_all_tasks()
            saved_tasks = get_saved_tasks()
            stats_map = get_task_stats_map()

            for item in all_cards:
                changes = []
                card_id = item.get('card_id')
                board_id = item.get('board_id')
                cid_link = f'<a href="{card_url(item.get("board_id"), card_id)}">{card_id}</a>'

                new_comments = int(item.get('comments_count', 0))
                new_attachments = int(item.get('attachments_count', 0))

                saved = saved_tasks.get(card_id)

                etag_new = item.get('etag')
                etag_old = saved.get('etag') if saved else None
                etag_same = bool(saved and (etag_new is not None) and (etag_old == etag_new))

                need_mig_update = bool(
                    saved and (saved.get('prev_stack_id') is None) and (saved.get('next_stack_id') is None)
                )

                if is_debug():
                    need_cooldown = False
                else:
                    need_cooldown = item['lastModified'] < POLL_INTERVAL

                if need_cooldown:
                    continue

                # === БД-операции выполняются ВСЕГДА, независимо от исключений ===
                if not saved:
                    changes_flag = True
                    save_task_to_db(
                        card_id, item['title'], item['description'],
                        item['board_id'], item['board_title'],
                        item['stack_id'], item['stack_title'],
                        item.get('prev_stack_id'), item.get('prev_stack_title'),
                        item.get('next_stack_id'), item.get('next_stack_title'),
                        item.get('duedate'), item.get('done'), etag_new
                    )
                    upsert_task_stats(card_id, new_comments, new_attachments)
                    stats_map[card_id] = {
                        "comments_count": new_comments,
                        "attachments_count": new_attachments
                    }
                elif not etag_same:
                    if item['done'] and item['next_stack_id'] is not None:
                        info = in_done_stack(item)
                        if info is not None:
                            item['stack_title'], item['stack_id'] = info
                            item['prev_stack_id'], item['next_stack_id'], item['prev_stack_title'], item[
                                'next_stack_title'] = None, None, None, None
                    if saved['stack_id'] != item['stack_id']:
                        changes.append(f"Колонка: <b>{sanitize(saved['stack_title'])}</b> → <b>{sanitize(item['stack_title'])}</b>")
                    UTC = timezone.utc
                    od = saved['duedate'].replace(tzinfo=UTC).astimezone(MSK).strftime("%y-%m-%d %H:%M") if saved[
                        'duedate'] else None
                    nd = item['duedate'].replace(tzinfo=UTC).astimezone(MSK).strftime("%y-%m-%d %H:%M") if item[
                        'duedate'] else None
                    if od != nd:
                        changes.append([saved['duedate'], item['duedate']])
                    if saved['title'] != item['title']:
                        changes.append(f"Заголовок: {sanitize(saved['title'])} → {sanitize(item['title'])}")
                    if saved['description'] != item['description']:
                        text = change_description(saved['description'], item['description'])
                        changes.append(f"Описание изменилось:<br>\n{text}")

                    if changes or (etag_old is None) or (etag_new is None) or need_mig_update:
                        changes_flag = True
                        update_task_in_db(
                            card_id, item['title'], item['description'],
                            item['board_id'], item['board_title'],
                            item['stack_id'], item['stack_title'],
                            item.get('prev_stack_id'), item.get('prev_stack_title'),
                            item.get('next_stack_id'), item.get('next_stack_title'),
                            item.get('duedate'), item.get('done'), etag_new
                        )

                    old_stats = stats_map.get(card_id, {"comments_count": 0, "attachments_count": 0})
                    inc_comments = new_comments - int(old_stats.get('comments_count', 0))
                    inc_attachments = new_attachments - int(old_stats.get('attachments_count', 0))

                    # === Уведомления о комментариях/вложениях ТОЛЬКО если не в исключениях ===
                    if _should_notify(card_id):

                        # РАБОТА С КОММЕНТАРИЯМИ И ВЛОЖЕНИЯМИ ТУТ
                        if inc_attachments != 0:
                            attachments_data = item.get('attachments_data') or []

                            id_to_path_map = {att['file_id']: att['path'] for att in attachments_data}

                            attachments_api = set(id_to_path_map.keys())
                            attachments_db = get_task_attachments(card_id)
                            news_attachments = attachments_api - attachments_db
                            old_attachments = attachments_db - attachments_api
                            for file_id in old_attachments:
                                delete_task_attachment(card_id, file_id)

                            url_attachment = []
                            count_media = 1
                            for file_id in news_attachments:
                                url = get_url_attachment(id_to_path_map.get(file_id))
                                if url is not None:
                                    url_attachment.append(f'<a href="{url}/preview">медиа {count_media}</a>')
                                    count_media += 1
                                save_task_attachment(card_id, file_id)

                            url_text = ' | '.join(url_attachment)
                        comment_text = ''
                        if inc_comments != 0:
                            comments_data = item.get('comments_data') or []
                            id_to_info_map = {comm['comment_id']: {'author': comm['author'], 'message': comm['message']} for comm in comments_data}
                            comments_api = set(id_to_info_map.keys())
                            comments_db = get_task_comments(card_id)
                            news_comments = comments_api - comments_db
                            old_comments = comments_db - comments_api
                            for comment_id in old_comments:
                                delete_task_comment(card_id, comment_id)

                            comment_text = '<blockquote expandable>'
                            list(news_comments).sort()
                            for comment_id in news_comments:
                                data = id_to_info_map.get(comment_id)
                                if data is not None:
                                    comment_text += f"<b>{escape_html(data.get('author'))}:</b> {user_block_q(data.get('message'))}<br>\n"
                                save_task_comment(card_id, comment_id)

                            if comment_text[-1] == '\n': comment_text = comment_text[:-1]
                            comment_text += "</blockquote>\n"

                        kb = InlineKeyboardMarkup()
                        kb.add(InlineKeyboardButton(text="Открыть на клауде", url=card_url(item["board_id"], card_id)))
                        new_comment_text = change_ping_on_tg(comment_text, login_map)
                        if inc_comments > 0:
                            send_log(
                                "💬 Новые комментарии:" + "<br>\n"
                                                          f"{inc_comments} в «{sanitize(item['title'])}»<br>\n{new_comment_text}",
                                board_id=item['board_id'],
                                tag_ids=item.get('tag_ids', []),
                                reply_markup=kb,
                            )
                        elif inc_comments < 0:
                            send_log(
                                "🗑 Удалены комментарии: " + "<br>\n"
                                                             f"{-inc_comments} в «{sanitize(item['title'])}»",
                                board_id=item['board_id'],
                                tag_ids=item.get('tag_ids', []),
                                reply_markup=kb,
                            )

                        if inc_attachments > 0:
                            send_log(
                                "📎 Новые вложения:" + "<br>\n"
                                                       f"{inc_attachments} в «{sanitize(item['title'])}»<br>\n{url_text}",
                                board_id=item['board_id'],
                                tag_ids=item.get('tag_ids', []),
                                reply_markup=kb,
                            )
                        elif inc_attachments < 0:
                            send_log(
                                "🗑 Удалены вложения: " + "<br>\n"
                                                          f" {-inc_attachments} в «{sanitize(item['title'])}»",
                                board_id=item['board_id'],
                                tag_ids=item.get('tag_ids', []),
                                reply_markup=kb,
                            )

                    if (inc_comments != 0) or (inc_attachments != 0) or (card_id not in stats_map):
                        upsert_task_stats(card_id, new_comments, new_attachments)
                        stats_map[card_id] = {"comments_count": new_comments, "attachments_count": new_attachments}
                elif need_mig_update:
                    update_task_in_db(
                        card_id, item['title'], item['description'],
                        item['board_id'], item['board_title'],
                        item['stack_id'], item['stack_title'],
                        item.get('prev_stack_id'), item.get('prev_stack_title'),
                        item.get('next_stack_id'), item.get('next_stack_title'),
                        item.get('duedate'), item.get('done'), etag_new
                    )

                # labels
                labels_api = set(item.get('labels', []))
                labels_db = get_task_labels(card_id)
                new_labels = labels_api - labels_db
                old_labels = labels_db - labels_api
                for label in old_labels:
                    delete_task_label(card_id, label)

                for label in new_labels:
                    save_task_label(card_id, label, (item.get('tag_map') or {}).get(label))
                # Обновляем ID и для уже сохранённых меток (для снимка известных тегов).
                for label, label_id in (item.get('tag_map') or {}).items():
                    save_task_label(card_id, label, label_id)

                # === Работа с назначенными (БД) — всегда ===
                assigned_logins_db = get_task_assignees(card_id)
                assigned_logins_api = set(item.get('assigned_logins', []))
                new_assignees = assigned_logins_api - assigned_logins_db
                old_assignees = assigned_logins_db - assigned_logins_api

                for login in old_assignees:
                    delete_task_assignee(card_id, login)

                for login in new_assignees:
                    save_task_assignee(card_id, login)

                tg_ids = [login_map[login] for login in assigned_logins_api if login in login_map]
                # === Уведомления новым назначенным ТОЛЬКО если не в исключениях ===
                if _should_notify(card_id):
                    for login in new_assignees:
                        tg_id = login_map.get(login)
                        if tg_id:
                            kb = InlineKeyboardMarkup()
                            prev_stack_id = item.get('prev_stack_id')
                            next_stack_id = item.get('next_stack_id')
                            if prev_stack_id is not None:
                                kb.add(InlineKeyboardButton(
                                    text=f"⬅ {item.get('prev_stack_title')}",
                                    callback_data=f"move:{item['board_id']}:{item['stack_id']}:{card_id}:{prev_stack_id}"
                                ))
                            if next_stack_id is not None:
                                kb.add(InlineKeyboardButton(
                                    text=f"➡ {item.get('next_stack_title')}",
                                    callback_data=f"move:{item['board_id']}:{item['stack_id']}:{card_id}:{next_stack_id}"
                                ))

                            need_zone = get_timezone(tg_id)
                            duedat = item['duedate'] if item['duedate'] else "—"
                            if isinstance(duedat, datetime):
                                duedat_str = format_to_timezone(duedat, tz=need_zone) if duedat else "—"
                            else:
                                duedat_str = str(duedat)
                            user_msg = (
                                f"🆕 Новая задача: <b>{sanitize(item['title'])}</b><br>\n"
                                f"Labels: {''.join(f'[{_to_hashtag(lab)}]' for lab in item['labels']) or '—'}<br>\n"
                                f"Board: {sanitize(item['board_title'])}<br>\n"
                                f"Column: {sanitize(item['stack_title'])}<br>\n"
                                f"Due: {duedat_str}<br>\n"
                                f"Description: <br>\n<blockquote expandable>{user_block_q(item['description']) or '—'}</blockquote>"
                            )
                            user_msg_new = change_ping_on_tg(user_msg, login_map)
                            kb.add(
                                InlineKeyboardButton(text="Открыть на клауде", url=card_url(item["board_id"], card_id)))
                            send_message_limited(
                                tg_id,
                                user_msg_new,
                                reply_markup=kb,
                            )

                # === Уведомление о новой задаче в лог ТОЛЬКО если не в исключениях ===
                if not saved and _should_notify(card_id):
                    kb = InlineKeyboardMarkup()
                    kb.add(InlineKeyboardButton(text="Открыть на клауде", url=card_url(item["board_id"], card_id)))
                    send_log(
                        change_ping_on_tg(f"🆕 <b>Новая задача</b>: {sanitize(item['title'])}<br>\n"
                        f"Labels: {''.join(f'[{_to_hashtag(lab)}]' for lab in item['labels']) or '—'}<br>\n"
                        f"Board: {sanitize(item['board_title'])}<br>\n"
                        f"Column: {sanitize(item['stack_title'])}<br>\n"
                        f"Due: {item['duedate'] or '—'}<br>\n"
                        f"Description: <br>\n<blockquote expandable>{user_block_q(item['description']) or '—'}</blockquote>", login_map),
                        board_id=item['board_id'],
                        tag_ids=item.get('tag_ids', []),
                        reply_markup=kb,
                    )
                # === Уведомления об изменениях ТОЛЬКО если не в исключениях ===
                elif saved and changes and _should_notify(card_id):
                    kb = InlineKeyboardMarkup()
                    kb.add(InlineKeyboardButton(text="Открыть на клауде", url=card_url(item["board_id"], card_id)))
                    for tg_id in tg_ids:
                        need_zone = get_timezone(tg_id)
                        for i in range(len(changes)):
                            if isinstance(changes[i], list):
                                od = changes[i][0].dt if changes[i][0] else "—"
                                if isinstance(od, datetime):
                                    od = format_to_timezone(od, tz=need_zone) if od else "—"
                                else:
                                    od = str(od)

                                nd = changes[i][1].dt if changes[i][1] else "—"
                                if isinstance(nd, datetime):
                                    nd = format_to_timezone(nd, tz=need_zone) if nd else "—"
                                else:
                                    nd = str(nd)
                                changes[i] = f"Due: <code>{code_text(od or '—')}</code> → <code>{code_text(nd or '—')}</code>"
                        send_message_limited(
                            tg_id,
                            f"✏️ <b>Изменения в карточке</b> «{sanitize(item['title'])}» (ID {cid_link}):<br>\n" + "<br>\n".join(changes),
                            reply_markup=kb,
                        )

                    for i in range(len(changes)):
                        if isinstance(changes[i], list):
                            od = changes[i][0].dt if changes[i][0] else "—"
                            if isinstance(od, datetime):
                                od = format_to_timezone(od, tz=get_timezone(None)) if od else "—"
                            else:
                                od = str(od)

                            nd = changes[i][1].dt if changes[i][1] else "—"
                            if isinstance(nd, datetime):
                                nd = format_to_timezone(nd, tz=get_timezone(None)) if nd else "—"
                            else:
                                nd = str(nd)
                            changes[i] = f"Due: <code>{code_text(od or '—')}</code> → <code>{code_text(nd or '—')}</code>"
                    new_changes = change_ping_on_tg(f"✏️ <b>Изменения в карточке</b> «{sanitize(item['title'])}»:<br>\n" + "<br>\n".join(changes), login_map)
                    send_log(
                        new_changes,
                        board_id=item['board_id'],
                        tag_ids=item.get('tag_ids', []),
                        reply_markup=kb,
                    )

                # === Автоархивация: готова более ARCHIVE_AFTER_DAYS дней ===
                done_ts = item.get('done')
                if done_ts is not None and ARCHIVE_AFTER_DAYS > 0:
                    done_utc = done_ts.replace(tzinfo=timezone.utc) if done_ts.tzinfo is None else done_ts
                    now_utc = datetime.now(timezone.utc)
                    if (now_utc - done_utc) > archive_threshold:
                        if archive_card(item['board_id'], item['stack_id'], card_id):
                            days_done = (now_utc - done_utc).days
                            logger.info(
                                f"CLOUD: карточка «{sanitize(item['title'])}» (ID {card_id}) "
                                f"архивирована автоматически "
                                f"(готова {days_done} дн.)"
                            )
                            try:
                                delete_task_full(card_id)
                                logger.info(
                                    f"CLOUD: карточка {card_id} удалена из локальной БД"
                                )
                            except Exception as e:
                                logger.error(
                                    f"CLOUD: не удалось удалить карточку {card_id} "
                                    f"из БД после архивации: {e}"
                                )

            logger.info("CLOUD: " + ("изменения найдены." if changes_flag else "изменений не обнаружено."))
        except Exception as e:
            logger.error(f"CLOUD: ошибка плановой обработки задач — {e}")
            logger.debug(traceback.format_exc())
        time.sleep(POLL_INTERVAL)