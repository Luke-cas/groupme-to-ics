from datetime import datetime
from unittest import TestCase
from unittest.mock import patch
from flask import Flask
from icalendar import Calendar

import calendar_check as check
import utils


class Monthly(TestCase):
    def setUp(self):
        app = Flask(__name__)
        app.calendar_timezone = 'America/Chicago'
        app.groupme_calendar_name = 'Test'
        ctx = app.app_context()
        ctx.push()
        self.addCleanup(ctx.pop)
        self.rows = [dict(event_id=str(i), name='Private', start_at='2027-07-03T12:00:00-05:00',
                          end_at='2027-07-03T13:00:00-05:00') for i in range(8)]
        self.rows[0].update(is_all_day=True, start_at='2027-07-03T00:00:00-05:00',
                            end_at='2027-07-04T00:00:00-05:00')
        self.rows[-1]['deleted_at'] = 'removed'
        self.raw = utils.groupme_json_to_ics({'response':{'events':self.rows}})

    def test_count_changes(self):
        self.assertIn('PASS · 7/7', check.compare(self.rows,self.raw))
        self.assertNotIn('PASS',check.compare([],utils.groupme_json_to_ics({'response':{'events':[]}})))

    def test_ids(self):
        self.assertIn('extra 1',check.compare(self.rows[1:],self.raw))
        cal=Calendar.from_ical(self.raw)
        cal.add_component(cal.walk('VEVENT')[0])
        self.assertIn('Duplicate',check.compare(self.rows,cal.to_ical()))

    def test_wrong_time(self):
        for swap in [b'DTSTART:',b'DTSTART;TZID=America/New_York:']:
            self.assertNotIn('PASS',check.compare(self.rows,self.raw.replace(b'DTSTART;TZID=America/Chicago:',swap)))

    def test_privacy(self):
        self.rows[1]['name']='Changed'
        msg=check.compare(self.rows,self.raw)
        self.assertNotIn('PASS',msg)
        self.assertNotIn('Private',msg)

    def test_schedule(self):
        for month in (1,7):
            for day,hour,expected in [(19,8,False),(20,7,False),(20,8,True),(21,8,True),(23,8,False)]:
                self.assertEqual(check.scheduled(datetime(2027,month,day,hour,tzinfo=check.CENTRAL)),expected)

    @patch.dict('os.environ',{'CALENDAR_CHECK_CONFIG':'{"page":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}'})
    @patch('calendar_check.live')
    @patch('calendar_check.notion')
    def test_repeat(self,api,live):
        api.side_effect=[{'results':[{'id':'b','paragraph':{'rich_text':[{'plain_text':'Calendar check 2027-01 · PASS · 7/7'}]}}]}, {'properties':{}}]
        self.assertTrue(check.check(datetime(2027,1,20,10,tzinfo=check.CENTRAL)))
        live.assert_not_called()
        self.assertTrue(all(c.args[1]=='GET' for c in api.call_args_list))
