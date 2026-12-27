from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

from icalendar import vText


def localize_ical_property(prop, target_timezone):
    """Resolve aware, TZID, floating and all-day iCalendar values."""
    if prop is None:
        return None
    value = prop.dt
    if not isinstance(value, datetime):
        return value
    if value.tzinfo is not None:
        return value.astimezone(target_timezone)
    source_tzid = prop.params.get("TZID")
    if source_tzid:
        value = value.replace(tzinfo=ZoneInfo(str(source_tzid)))
        return value.astimezone(target_timezone)
    return value.replace(tzinfo=target_timezone)


def _ical_value_key(prop):
    if prop is None:
        return None
    value = localize_ical_property(prop, timezone.utc)
    if isinstance(value, datetime):
        return 'datetime', value.astimezone(timezone.utc)
    if isinstance(value, date):
        return 'date', value
    return 'value', str(value)


def find_event_component(ical, event_uid, recurrence_id=None):
    recurrence_key = _ical_value_key(recurrence_id)
    for component in ical.walk('VEVENT'):
        if str(component.get('UID')) != event_uid:
            continue
        component_recurrence = component.get('RECURRENCE-ID')
        if recurrence_id is None and component_recurrence is None:
            return component
        if recurrence_key == _ical_value_key(component_recurrence):
            return component
    return None


def select_response_component(ical, event_uid, recurrence_id=None):
    """Match Nextcloud Calendar's RSVP scope for recurring events.

    Server-expanded occurrences carry a RECURRENCE-ID even when the stored
    calendar object contains only the recurring master. In that case the web
    Calendar updates the master (the whole series) instead of creating a new
    exception. An already stored exception remains occurrence-scoped.
    """
    if recurrence_id is not None:
        occurrence = find_event_component(ical, event_uid, recurrence_id)
        if occurrence is not None:
            return occurrence, 'occurrence'

    master = find_event_component(ical, event_uid)
    if master is not None:
        return master, 'series'
    return None, None


def occurrence_key(component):
    recurrence_id = component.get('RECURRENCE-ID')
    if recurrence_id is None:
        return '-'
    kind, value = _ical_value_key(recurrence_id)
    if kind == 'datetime':
        return str(int(value.timestamp()))
    return value.isoformat()


def prepare_rsvp(ical, component):
    # Sabre 4.5.6 uses the last STATUS for the entire series when deciding
    # whether to send REPLY. Keep cancelled exceptions, but not at the end.
    events = ical.walk('VEVENT')
    master = next((e for e in events if 'RECURRENCE-ID' not in e), None)
    if any(str(e.get('STATUS', '')).upper() == 'CANCELLED'
           for e in (master, component) if e is not None):
        return False
    last_status = next((str(e['STATUS']).upper() for e in reversed(events) if 'STATUS' in e), None)
    if last_status == 'CANCELLED':
        active = component if 'STATUS' in component else master
        if active is None or 'STATUS' not in active:
            return False
        ical.subcomponents.remove(active)
        ical.subcomponents.append(active)
    return True


def attendee_status(component, user_email: str):
    if component is None:
        return None
    attendees = component.get('ATTENDEE')
    if attendees is None:
        return None
    if not isinstance(attendees, list):
        attendees = [attendees]
    normalized_email = user_email.strip().lower()
    matching_statuses = []
    for attendee in attendees:
        email = str(attendee).strip().lower().removeprefix('mailto:')
        if email == normalized_email:
            matching_statuses.append(
                str(attendee.params.get('PARTSTAT', 'NEEDS-ACTION')).upper()
            )
    if not matching_statuses:
        return None

    answered = [
        status for status in matching_statuses
        if status != 'NEEDS-ACTION'
    ]
    return answered[-1] if answered else matching_statuses[-1]


def set_attendee_partstat(component, user_email: str, new_status: str) -> bool:
    attendees = component.get('ATTENDEE') if component is not None else None
    if attendees is None:
        return False
    if not isinstance(attendees, list):
        attendees = [attendees]
    normalized_email = user_email.strip().lower()
    updated = False
    for attendee in attendees:
        email = str(attendee).strip().lower().removeprefix('mailto:')
        if email == normalized_email:
            attendee.params['PARTSTAT'] = vText(new_status)
            updated = True
    return updated
