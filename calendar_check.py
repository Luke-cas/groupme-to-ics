"""Check the public subscription against fresh GroupMe data. No staff writes."""
from datetime import date, datetime, timedelta
import json
import os
import re
from zoneinfo import ZoneInfo

CENTRAL = ZoneInfo('America/Chicago')


def scheduled(now):
    # Heroku Scheduler operates in UTC. Use a local gate even across DST.
    return 20 <= now.day <= 22 and 8 <= now.hour <= 20


def boundary(item, field, expected, all_day):
    from dateutil.parser import isoparse
    actual = item.decoded(field)
    if all_day:
        return type(actual) is date and actual == expected and 'TZID' not in item[field].params
    if not isinstance(actual, datetime) or actual.tzinfo is None:
        return False
    instant = isoparse(expected)
    if instant.tzinfo is None:
        return False
    local = instant.astimezone(CENTRAL)
    if local.fold:
        # UTC distinguishes the second instance of a repeated fall hour.
        return actual.utcoffset() == timedelta(0) and actual.timestamp() == local.timestamp()
    return (item[field].params.get('TZID') == CENTRAL.key
            and actual.isoformat() == local.isoformat())


def compare(rows, raw):
    from icalendar import Calendar
    cal = Calendar.from_ical(raw)
    if cal.name != 'VCALENDAR' or cal.get('X-WR-TIMEZONE') != CENTRAL.key:
        return 'Invalid calendar or timezone'
    if 'critical error' in str(cal.get('X-WR-CALNAME', '')).lower():
        return 'Calendar error response'
    src = [r for r in rows if not r.get('deleted_at')]
    events = cal.walk('VEVENT')
    items = {str(e['UID']): e for e in events}
    ids = {str(r['event_id']) for r in src}
    if len(ids) != len(src) or len(items) != len(events):
        return 'Duplicate event IDs'
    if ids != items.keys():
        return f'Missing {len(ids-items.keys())}, extra {len(items.keys()-ids)}'
    if not src:
        return 'No active records to verify'
    days = bad = 0
    for row in src:
        event = items[str(row['event_id'])]
        all_day = bool(row.get('is_all_day'))
        days += all_day
        a, b = row['start_at'], row.get('end_at')
        if all_day:
            a = date.fromisoformat(a[:10])
            b = max(date.fromisoformat(b[:10]), a+timedelta(days=1)) if b else a+timedelta(days=1)
        valid = (str(event['SUMMARY']).strip() == row['name'].strip()
                 and boundary(event, 'DTSTART', a, all_day)
                 and (boundary(event, 'DTEND', b, all_day) if b else 'DTEND' not in event))
        bad += not valid
    if bad:
        return f'{bad} of {len(src)} titles or time boundaries differ'
    if days < len(src) and CENTRAL.key not in [v.get('TZID') for v in cal.walk('VTIMEZONE')]:
        return 'Missing time zone definition'
    return f'PASS · {len(src)}/{len(src)} matched · {len(src)-days} Central timed, {days} all-day'


def live(cfg):
    import requests
    gid = os.environ['GROUPME_GROUP_ID']
    if not gid.isdecimal() or not re.fullmatch(r'[a-z0-9-]+[.]herokuapp[.]com', cfg['host']):
        raise ValueError('config')
    source = requests.get('https://api.groupme.com/v3/conversations/'+gid+'/events/list',
                          headers={'X-Access-Token':os.environ['GROUPME_API_KEY']},
                          allow_redirects=False, timeout=(4,12))
    if source.status_code != 200:
        return f'GroupMe HTTP {source.status_code}'
    rows = source.json()['response']['events']
    if not isinstance(rows, list):
        return 'Invalid GroupMe response'
    feed = requests.get('https://'+cfg['host']+'/calendar.ics',
                        allow_redirects=False, timeout=(6,45))
    if feed.status_code != 200:
        return f'Feed HTTP {feed.status_code}'
    if not feed.headers.get('Content-Type','').lower().startswith('text/calendar'):
        return 'Invalid feed content type'
    return compare(rows, feed.content)


def notion(cfg, method, path, body=None):
    import requests
    res = requests.request(method, 'https://api.notion.com/v1/'+path,
                           headers={'Authorization':'Bearer '+cfg['token'],
                                    'Notion-Version':'2022-06-28'},
                           json=body, timeout=(5,15), allow_redirects=False)
    if res.status_code != 200:
        print('Notion', method, path.split('/')[0], res.status_code, flush=True)
        raise RuntimeError
    return res.json()


def check(now):
    cfg = json.loads(os.environ['CALENDAR_CHECK_CONFIG'])
    page = cfg['page']
    if not re.fullmatch('[a-f0-9]{32}', page):
        raise ValueError
    marker = now.strftime('Calendar check %Y-%m · ')
    children = 'blocks/'+page+'/children'
    cursor = ''
    previous = None
    while True:
        result = notion(cfg, 'GET', children+cursor)
        for block in result['results']:
            old = ''.join(x['plain_text'] for x in block.get('paragraph',{}).get('rich_text',[]))
            if old.startswith(marker):
                previous = block['id'], old
        if not result.get('has_more'):
            break
        cursor = '?start_cursor='+result['next_cursor']
    if previous and previous[1].startswith(marker+'PASS'):
        outcome = previous[1]
    else:
        try:
            status = live(cfg)
        except Exception as exc:
            status = 'Validation unavailable '+type(exc).__name__
        state = '' if status.startswith('PASS') else ('REVIEW · ' if previous else 'RETRY · ')
        outcome = marker+state+status+now.strftime(' · %b %d %H:%M %Z')
        paragraph = {'rich_text':[{'type':'text','text':{'content':outcome}}]}
        if previous:
            saved = notion(cfg,'PATCH','blocks/'+previous[0],{'paragraph':paragraph})
        else:
            saved = notion(cfg,'PATCH',children,{'children':[{'object':'block','type':'paragraph',
                                                             'paragraph':paragraph}]})['results'][0]
        if ''.join(x['plain_text'] for x in saved['paragraph']['rich_text']) != outcome:
            raise RuntimeError
    print(outcome, flush=True)
    passed = outcome.startswith(marker+'PASS')
    if not passed:
        return False
    due = (now.date().replace(day=1)+timedelta(days=32)).replace(day=20).isoformat()
    path = 'pages/'+page
    fields = notion(cfg,'GET',path)['properties']
    if 'Due date' in fields and 'Next action' in fields:
        action = 'Review the next automatic GroupMe-to-feed comparison on '+due+'.'
        if ((fields['Due date']['date'] or {}).get('start') != due or
                ''.join(i['plain_text'] for i in fields['Next action']['rich_text']) != action):
            notion(cfg,'PATCH',path,{'properties':{'Due date':{'date':{'start':due}},
                    'Next action':{'rich_text':[{'text':{'content':action}}]}}})
    return True


if __name__ == '__main__':
    now = datetime.now(CENTRAL)
    if scheduled(now):
        try:
            ok = check(now)
        except Exception as exc:
            print('Calendar check unavailable', type(exc).__name__)
            raise SystemExit(1) from None
        if not ok:
            raise SystemExit(1)
