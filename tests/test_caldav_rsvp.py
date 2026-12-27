import os
import unittest
from unittest.mock import Mock, patch

from icalendar import Calendar

os.environ.setdefault('BOT_TOKEN', '123456:abcdefghijklmnopqrstuvwxyzABCDE')
os.environ.setdefault('BASE_URL', 'https://example.invalid')
os.environ.setdefault('NEXTCLOUD_USER', 'calendar')
os.environ.setdefault('NEXTCLOUD_PASS', 'secret')
os.environ.setdefault('MYSQL_USER', 'test')
os.environ.setdefault('MYSQL_PASS', 'test')
os.environ.setdefault('MYSQL_DB', 'test')
os.environ.setdefault('WEB_CALDAV_URL', 'https://example.invalid/remote.php/dav')

from source.caldav_rsvp import (  # noqa: E402
    attendee_status,
    select_response_component,
    set_attendee_partstat,
)
from source import nc_calendar  # noqa: E402


MASTER_ICS = b"""BEGIN:VCALENDAR\r
VERSION:2.0\r
PRODID:-//JouTak test//EN\r
BEGIN:VEVENT\r
UID:sync-event\r
DTSTART;TZID=Europe/Moscow:20261029T220000\r
DTEND;TZID=Europe/Moscow:20261029T230000\r
RRULE:FREQ=WEEKLY;BYDAY=TH\r
ORGANIZER:mailto:calendar@example.com\r
ATTENDEE;PARTSTAT=NEEDS-ACTION;RSVP=TRUE:mailto:user@example.com\r
END:VEVENT\r
END:VCALENDAR\r
"""

EXPANDED_ICS = b"""BEGIN:VCALENDAR\r
VERSION:2.0\r
PRODID:-//JouTak test//EN\r
BEGIN:VEVENT\r
UID:sync-event\r
RECURRENCE-ID;TZID=Europe/Moscow:20261029T220000\r
DTSTART;TZID=Europe/Moscow:20261029T220000\r
DTEND;TZID=Europe/Moscow:20261029T230000\r
ORGANIZER:mailto:calendar@example.com\r
ATTENDEE;PARTSTAT=NEEDS-ACTION;RSVP=TRUE:mailto:user@example.com\r
END:VEVENT\r
END:VCALENDAR\r
"""

EXCEPTION_ICS = MASTER_ICS.replace(
    b"END:VCALENDAR\r\n",
    b"""BEGIN:VEVENT\r
UID:sync-event\r
RECURRENCE-ID;TZID=Europe/Moscow:20261105T220000\r
DTSTART;TZID=Europe/Moscow:20261105T223000\r
DTEND;TZID=Europe/Moscow:20261105T233000\r
ORGANIZER:mailto:calendar@example.com\r
ATTENDEE;PARTSTAT=NEEDS-ACTION;RSVP=TRUE:mailto:user@example.com\r
END:VEVENT\r
END:VCALENDAR\r
""",
)

DUPLICATE_ATTENDEE_ICS = b"""BEGIN:VCALENDAR\r
VERSION:2.0\r
PRODID:-//JouTak test//EN\r
BEGIN:VEVENT\r
UID:sync-event\r
RECURRENCE-ID;TZID=Europe/Moscow:20261029T220000\r
DTSTART;TZID=Europe/Moscow:20261029T220000\r
DTEND;TZID=Europe/Moscow:20261029T230000\r
ORGANIZER:mailto:calendar@example.com\r
ATTENDEE;CN=Person;PARTSTAT=NEEDS-ACTION;RSVP=TRUE:mailto:Person@example.com\r
ATTENDEE;CN=Person;PARTSTAT=ACCEPTED:mailto:person@example.com\r
END:VEVENT\r
END:VCALENDAR\r
"""


class CalDavRsvpSelectionTests(unittest.TestCase):
    def test_generated_occurrence_updates_master_without_adding_exception(self):
        stored = Calendar.from_ical(MASTER_ICS)
        expanded = Calendar.from_ical(EXPANDED_ICS)
        recurrence_id = expanded.walk('VEVENT')[0].get('RECURRENCE-ID')
        original_count = len(stored.walk('VEVENT'))

        component, scope = select_response_component(
            stored, 'sync-event', recurrence_id
        )
        self.assertEqual(scope, 'series')
        self.assertIsNone(component.get('RECURRENCE-ID'))
        self.assertTrue(set_attendee_partstat(
            component, 'user@example.com', 'ACCEPTED'
        ))
        self.assertEqual(len(stored.walk('VEVENT')), original_count)
        self.assertEqual(
            attendee_status(component, 'user@example.com'), 'ACCEPTED'
        )
        attendee = component.get('ATTENDEE')
        self.assertEqual(str(attendee.params['RSVP']).upper(), 'TRUE')

    def test_existing_exception_remains_occurrence_scoped(self):
        stored = Calendar.from_ical(EXCEPTION_ICS)
        exceptions = [
            component for component in stored.walk('VEVENT')
            if component.get('RECURRENCE-ID') is not None
        ]
        recurrence_id = exceptions[0].get('RECURRENCE-ID')

        component, scope = select_response_component(
            stored, 'sync-event', recurrence_id
        )
        self.assertEqual(scope, 'occurrence')
        self.assertIs(component, exceptions[0])

    def test_duplicate_attendee_prefers_answer_and_updates_every_copy(self):
        stored = Calendar.from_ical(DUPLICATE_ATTENDEE_ICS)
        component = stored.walk('VEVENT')[0]

        self.assertEqual(
            attendee_status(component, 'person@example.com'), 'ACCEPTED'
        )
        participants = nc_calendar.get_all_participants(component)
        matching_participants = [
            participant for participant in participants
            if participant['email'] == 'person@example.com'
        ]
        self.assertEqual(len(matching_participants), 1)
        self.assertEqual(matching_participants[0]['status'], 'ACCEPTED')

        self.assertTrue(set_attendee_partstat(
            component, 'person@example.com', 'DECLINED'
        ))
        matching = [
            attendee for attendee in component.get('ATTENDEE')
            if str(attendee).lower().removeprefix('mailto:')
            == 'person@example.com'
        ]
        self.assertEqual(len(matching), 2)
        self.assertEqual(
            [str(attendee.params['PARTSTAT']) for attendee in matching],
            ['DECLINED', 'DECLINED'],
        )


class CalDavRsvpRequestTests(unittest.TestCase):
    def _configure_client(
            self, dav_client_cls, get_credentials, etag,
            expanded_ics=EXPANDED_ICS, raw_ics=MASTER_ICS):
        get_credentials.return_value = ('user', 'token')

        expanded_event = Mock()
        expanded_event.icalendar_instance = Calendar.from_ical(expanded_ics)

        raw_event = Mock()
        raw_event.icalendar_instance = Calendar.from_ical(raw_ics)
        raw_event.get_property.return_value = etag
        raw_event.url = 'https://example.invalid/calendars/user/sync.ics'

        calendar = Mock()
        calendar.url = 'https://example.invalid/calendars/user/personal/'
        calendar.name = 'Personal'
        calendar.date_search.return_value = [expanded_event]
        calendar.search.return_value = [raw_event]

        principal = Mock()
        principal.calendars.return_value = [calendar]
        principal.calendar_user_address_set.return_value = ['mailto:calendar@example.com']
        client = Mock()
        client.principal.return_value = principal
        dav_client_cls.return_value = client
        return client, calendar, raw_event

    @patch.object(nc_calendar, 'get_user_credentials_from_db')
    @patch.object(nc_calendar, 'DAVClient')
    def test_update_matches_cloud_payload_and_uses_report_etag(
            self, dav_client_cls, get_credentials):
        client, calendar, raw_event = self._configure_client(
            dav_client_cls, get_credentials, '"etag-from-report"'
        )
        client.put.return_value = Mock(status=204)

        self.assertTrue(nc_calendar.update_event_partstat(
            'sync-event', 'user@example.com', 'ACCEPTED'
        ))

        self.assertEqual(calendar.search.call_count, 2)
        raw_event.get_property.assert_called_once()
        etag_property = raw_event.get_property.call_args.args[0]
        self.assertIsInstance(etag_property, nc_calendar.dav.GetEtag)
        self.assertEqual(
            raw_event.get_property.call_args.kwargs, {'use_cached': True}
        )
        _, body, headers = client.put.call_args.args
        saved = Calendar.from_ical(body)
        components = saved.walk('VEVENT')
        self.assertEqual(len(components), 1)
        self.assertIsNone(components[0].get('RECURRENCE-ID'))
        self.assertEqual(
            attendee_status(components[0], 'user@example.com'), 'ACCEPTED'
        )
        self.assertEqual(headers['If-Match'], '"etag-from-report"')

    @patch.object(nc_calendar, 'get_user_credentials_from_db')
    @patch.object(nc_calendar, 'DAVClient')
    def test_update_does_not_fall_back_to_an_unconditional_put(
            self, dav_client_cls, get_credentials):
        client, _, raw_event = self._configure_client(
            dav_client_cls, get_credentials, '"etag-from-report"'
        )
        client.put.return_value = Mock(status=412)
        client.request.return_value = Mock(status=200, raw=MASTER_ICS)

        self.assertFalse(nc_calendar.update_event_partstat(
            'sync-event', 'user@example.com', 'ACCEPTED'
        ))

        client.put.assert_called_once()
        client.request.assert_called_once_with(raw_event.url, 'GET')

    @patch.object(nc_calendar, 'get_user_credentials_from_db')
    @patch.object(nc_calendar, 'DAVClient')
    def test_existing_duplicate_answer_does_not_trigger_another_put(
            self, dav_client_cls, get_credentials):
        client, _, _ = self._configure_client(
            dav_client_cls,
            get_credentials,
            '"etag-from-report"',
            expanded_ics=DUPLICATE_ATTENDEE_ICS,
            raw_ics=DUPLICATE_ATTENDEE_ICS,
        )

        self.assertTrue(nc_calendar.update_event_partstat(
            'sync-event', 'person@example.com', 'ACCEPTED'
        ))

        client.put.assert_not_called()

    @patch.object(nc_calendar, 'get_user_credentials_from_db')
    @patch.object(nc_calendar, 'DAVClient')
    def test_cancelled_tail_and_retry_of_lost_reply(self, dav_client_cls, get_credentials):
        stored = Calendar.from_ical(EXCEPTION_ICS)
        active = stored.walk('VEVENT')[1]
        active.add('status', 'CONFIRMED')
        cancelled = Calendar.from_ical(EXPANDED_ICS).walk('VEVENT')[0]
        cancelled.add('status', 'CANCELLED')
        stored.add_component(cancelled)
        expanded = EXPANDED_ICS.replace(b'20261029', b'20261105')
        client, calendar, event = self._configure_client(
            dav_client_cls, get_credentials, '"old"', expanded, stored.to_ical()
        )
        client.put.return_value.status = 204
        pending = Mock(icalendar_instance=Calendar.from_ical(stored.to_ical()))
        set_attendee_partstat(event.icalendar_instance.walk('VEVENT')[1], 'user@example.com', 'ACCEPTED')
        event.get_property.side_effect = ['"old"', '"fresh"']
        calendar.search.side_effect = [[event], [pending], [event], [event]]
        key = nc_calendar.occurrence_key(active)
        self.assertTrue(nc_calendar.update_event_partstat('sync-event', 'user@example.com', 'ACCEPTED', key))
        silent, reply = client.put.call_args_list
        self.assertEqual(silent.args[2]['Schedule-Reply'], 'F')
        self.assertEqual(silent.args[2]['If-Match'], '"old"')
        self.assertNotIn('Schedule-Reply', reply.args[2])
        self.assertEqual(reply.args[2]['If-Match'], '"fresh"')
        master, other, target = Calendar.from_ical(reply.args[1]).walk('VEVENT')
        self.assertEqual(other['STATUS'], 'CANCELLED')
        self.assertEqual(nc_calendar.occurrence_key(target), key)
        self.assertEqual([attendee_status(e, 'user@example.com') for e in (master, other, target)],
                         ['NEEDS-ACTION', 'NEEDS-ACTION', 'ACCEPTED'])

    @patch.object(nc_calendar, 'sleep')
    @patch.object(nc_calendar, 'get_user_credentials_from_db')
    @patch.object(nc_calendar, 'DAVClient')
    def test_204_without_organizer_confirmation_fails(self, dav_client_cls, get_credentials, _sleep):
        client, calendar, event = self._configure_client(dav_client_cls, get_credentials, '"etag"')
        calendar.search.side_effect = [[event], [Mock(icalendar_instance=Calendar.from_ical(MASTER_ICS))]]
        client.put.return_value.status = 204
        client.request.return_value = Mock(status=200, raw=MASTER_ICS)
        self.assertFalse(nc_calendar.update_event_partstat('sync-event', 'user@example.com', 'ACCEPTED'))
        client.put.assert_called_once()
        self.assertEqual(client.request.call_count, 2)


class CalDavCallbackTests(unittest.TestCase):
    def test_acknowledge_before_scheduling_and_do_not_show_unconfirmed_success(self):
        from source import callbacks

        call = Mock(data='c_ACCEPTED_sync-event_1798138800_2')
        button = Mock(callback_data=call.data)
        call.message.reply_markup.keyboard = [[button]]
        with patch.object(callbacks, 'get_email_by_tg_id', return_value='user@example.com'), \
                patch.object(callbacks, 'get_auth_login_by_tg_id', return_value='user'), \
                patch.object(callbacks.bot, 'answer_callback_query') as ack, \
                patch.object(callbacks._rsvp_worker, 'submit') as submit:
            callbacks.handle_rsvp(call)
            ack.assert_called_once()
            submit.assert_called_once_with(callbacks._finish_rsvp, call, 'sync-event',
                                           'user@example.com', 'ACCEPTED', '1798138800', 2)
            with patch.object(callbacks, 'update_event_partstat', return_value=False), \
                    patch.object(callbacks, 'msg_design_from_button', return_value=('event', 'NEEDS-ACTION')), \
                    patch.object(callbacks, 'edit_message_limited') as edit:
                fn, *args = submit.call_args.args
                fn(*args)
                self.assertIsNone(button.style)
                self.assertIn('Не удалось подтвердить', edit.call_args.kwargs['text'])
                ack.assert_called_once()


if __name__ == '__main__':
    unittest.main()
