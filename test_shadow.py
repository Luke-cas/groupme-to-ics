import unittest
from datetime import datetime
from unittest.mock import Mock, patch
import shadow as s


class TestPilot(unittest.TestCase):
    def test_intents(self):
        for text, expected in [('Not ready for pickup','hold'),('pickup tomorrow','clarify'),
                               ('ready for pickup and estimate','estimate'),('Done','statusReview'),
                               ('Canceled pickup','cancelReview'),('updated the time for the event','edits'),
                               ('is going to pickup','rsvp'),('another ready','clarify')]:
            self.assertIn(expected,s.classify({'text':text},'dispatch'))
        self.assertNotIn('dispatchReview',s.classify({'text':'ready'},'shop'))
        self.assertNotIn('dispatchReview',s.classify({'text':'ready','system':True},'dispatch'))

    def test_calendar(self):
        for action, tag in [('created','events'),('user.going','rsvp'),('user.undecided','rsvp'),
                            ('updated','edits'),('cancelled','cancelReview'),('unknown','calendarReview')]:
            record = {'attachments':[{'type':'event'}], 'event':{'type':'calendar.event.'+action}}
            self.assertEqual(s.classify(record, 'dispatch'),[tag])

    def test_cutoff(self):
        for d, expected in [('2026-12-19T19',False),('2026-12-20T15',True),
                            ('2027-01-20T07',True),('2027-01-20T12',False),('2027-01-21T02',False)]:
            self.assertEqual(s.active(datetime.fromisoformat(d)),expected)

    @patch('shadow.requests.get')
    def test_history(self,get):
        now = datetime(2027,1,1,12,tzinfo=s.LOCAL)
        row = dict(created_at=int(now.timestamp()),id='1',group_id='2',text='private ready for pickup')
        r = Mock(status_code=200)
        r.json.return_value={'response':{'messages':[row]*100}}
        get.side_effect=[r,Mock(status_code=304),Mock(status_code=401),r]
        a=s.history('dispatch','2','dummy',s.START,now)
        self.assertEqual(a[now.date()]['pickup'],1)
        self.assertNotIn('private',str(a))
        self.assertRaises(s.Gap,s.history,'dispatch','2','dummy',s.START,now)
        self.assertRaises(s.Gap,s.history,'dispatch','3','dummy',s.START,now)

    @patch('shadow.Report')
    @patch('shadow.history')
    def test_window(self,h,r):
        from collections import defaultdict
        r.return_value.blocks=defaultdict(lambda:('', ''))
        h.return_value={}
        import json
        cfg=json.dumps({'groups':dict(zip(s.GROUPS,map(str,range(7))))})
        with patch.dict(s.os.environ,{'PILOT_CONFIG':cfg,'GROUPME_API_KEY':'dummy'}):
            s.run(datetime(2027,1,20,7,tzinfo=s.LOCAL))
            r.return_value.write.assert_any_call('Pilot totals','30/30 days closed · 0 entries')
            r.return_value.write.reset_mock()
            h.side_effect=s.Gap('http401')
            self.assertRaises(s.Gap,s.run,datetime(2027,1,1,9,tzinfo=s.LOCAL))
            self.assertEqual(r.return_value.write.call_count,1)


if __name__=='__main__':
    unittest.main()
