from datetime import date, timedelta
from unittest import TestCase

from flask import Flask
from icalendar import Calendar

import utils


class CalendarTest(TestCase):
    def setUp(self):
        app = Flask(__name__)
        app.calendar_timezone = 'America/Chicago'
        app.groupme_calendar_name = 'Test'
        ctx = app.app_context()
        ctx.push()
        self.addCleanup(ctx.pop)

    def render(self, start, end=None, **extra):
        row = dict(event_id='test', name='Test', start_at=start, end_at=end, **extra)
        raw = utils.groupme_json_to_ics({'response': {'events': [row]}})
        return Calendar.from_ical(raw)

    def test_seasons(self):
        for month, offset in [('01', -6), ('07', -5)]:
            cal = self.render(f'2027-{month}-05T15:00:00Z', f'2027-{month}-05T16:00:00Z')
            self.assertEqual(cal.walk('VTIMEZONE')[0]['TZID'], 'America/Chicago')
            item = cal.walk('VEVENT')[0]
            for field, hour in [('DTSTART', 15), ('DTEND', 16)]:
                self.assertEqual(item[field].params['TZID'], 'America/Chicago')
                self.assertEqual(item.decoded(field).hour, hour + offset)
                self.assertEqual(item.decoded(field).utcoffset(), timedelta(hours=offset))

    def test_fold(self):
        item = self.render('2026-11-01T01:30:00-06:00').walk('VEVENT')[0]
        self.assertEqual(item.decoded('DTSTART').hour, 7)
        self.assertEqual(item.decoded('DTSTART').utcoffset(), timedelta(0))

    def test_spring(self):
        item = self.render('2027-03-14T01:30:00-06:00', '2027-03-14T03:30:00-05:00').walk('VEVENT')[0]
        self.assertEqual(item.decoded('DTEND').timestamp()-item.decoded('DTSTART').timestamp(), 3600)

    def test_all_day(self):
        for end in [None, '2027-03-15T00:00:00-05:00']:
            item = self.render('2027-03-14T00:00:00-06:00', end, is_all_day=True).walk('VEVENT')[0]
            self.assertEqual(item.decoded('DTSTART'), date(2027, 3, 14))
            self.assertEqual(item.decoded('DTEND'), date(2027, 3, 15))
            self.assertNotIn('TZID', item['DTSTART'].params)

    def test_deleted(self):
        self.assertFalse(self.render('2026-12-15T10:00:00', deleted_at='removed').walk('VEVENT'))
