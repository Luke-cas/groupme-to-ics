"""Finite, aggregate-only shadow job. Run as a separate Scheduler command."""
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
import json
import os
import re
import time
from zoneinfo import ZoneInfo
import requests

LOCAL = ZoneInfo('America/Chicago')
START = date(2026, 12, 21)
CLOSE = START + timedelta(days=30)
DAY = timedelta(days=1)
GROUPS = ('dispatch', 'service', 'sales', 'shop', 'south', 'time', 'mat')


class Gap(Exception):
    pass


def classify(m, group):
    t = ' '.join((m.get('text') or '').lower().replace('’', "'").split())
    kind = (m.get('event') or {}).get('type', '')
    if kind == 'calendar.event.created':
        return ['events']
    if kind.startswith('calendar.event.user.'):
        return ['rsvp']
    if kind == 'calendar.event.updated':
        return ['edits']
    if kind in ('calendar.event.cancelled', 'calendar.event.canceled'):
        return ['cancelReview']
    if kind == 'gallery.album.create':
        return ['album']
    if kind.startswith('calendar.') or any(a.get('type') == 'event' for a in m.get('attachments', [])):
        return ['calendarReview']
    if re.search(r'\bcancell?ed\b', t):
        return ['cancelReview']
    if 'updated ' in t and 'event' in t:
        return ['edits']
    if re.search(r'\b(is (not )?going to|is undecided about|maybe going to|is interested in)\b', t):
        return ['rsvp']
    if m.get('system') or m.get('sender_type') in ('system', 'bot'):
        return ['system']
    if group == 'time':
        return ['availabilityReview']
    if re.search(r"\b(not ready|hold off|do not|don't|no longer|wait until|may total)\b", t):
        return ['hold']
    if re.match(r"^(done|completed|finished|picked up|delivered|on my way|i got it|on it)\b", t):
        return ['statusReview']
    if group != 'dispatch' or not re.search(r'\b(ready|pick[ -]?up)\b', t):
        return ['other']
    tags = ['dispatchReview']
    for tag, pattern in [('pickup', r'\bpick[ -]?up\b'), ('estimate', r'\bestimat(e|ing)\b'),
                         ('writeGo', r'\bwrite\s*(and|&|n)\s*go\b')]:
        if re.search(pattern, t):
            tags.append(tag)
    ambiguous = r'\b(tomorrow|later|will have|when|another|as well|maybe|might|if)\b'
    return tags + ['clarify' if re.search(ambiguous, t) else 'readyReview']


def details(gid, key):
    r = requests.get('https://api.groupme.com/v3/conversations/'+gid+'/events/list',
                     headers={'X-Access-Token': key}, timeout=(3, 8), allow_redirects=False)
    if r.status_code != 200:
        raise Gap('calendar'+str(r.status_code))
    result = {}
    for e in r.json()['response']['events']:
        flags = []
        if type(e.get('is_all_day')) is bool:
            flags.append('allDay' if e['is_all_day'] else 'timed')
        if e.get('going_count') == 0:
            flags.append('zeroRSVP')
        result[str(e['event_id'])] = flags
    return result


def history(group, gid, key, since, now):
    if not re.fullmatch('[0-9]+', gid):
        raise Gap('mapping')
    params = {'limit': 100}
    calendar = None
    seen = set()
    days = defaultdict(Counter)
    for _ in range(15):
        r = requests.get('https://api.groupme.com/v3/groups/'+gid+'/messages',
                         headers={'X-Access-Token': key}, params=params,
                         timeout=(3, 8), allow_redirects=False)
        if r.status_code == 304:
            if not seen:
                raise Gap('empty304')
            return days
        if r.status_code != 200:
            raise Gap('http'+str(r.status_code))
        rows = r.json()['response']['messages']
        if not isinstance(rows, list):
            raise Gap('shape')
        if not rows:
            return days
        crossed = False
        for m in rows:
            if str(m.get('group_id')) != gid:
                raise Gap('identity')
            stamp = datetime.fromtimestamp(int(m['created_at']), LOCAL)
            if stamp.date() < since:
                crossed = True
                continue
            if stamp > now or m['id'] in seen:
                continue
            seen.add(m['id'])
            tags = classify(m, group)
            if 'events' in tags:
                if calendar is None:
                    calendar = details(gid, key)
                eid = str(m['event']['data']['event']['id'])
                tags.extend(calendar.get(eid, ['detailUnavailable']))
                if group == 'time':
                    tags.append('availabilityReview')
            days[stamp.date()].update(['entries']+tags)
        if crossed or len(rows) < 100:
            return days
        cursor = rows[-1]['id']
        if cursor == params.get('before_id'):
            raise Gap('pagination')
        params['before_id'] = cursor
    raise Gap('limit')


class Report:
    def __init__(self, cfg):
        self.headers = {'Authorization': 'Bearer '+cfg['token'], 'Notion-Version': '2022-06-28'}
        self.blocks = {}
        page = cfg['report']
        if not re.fullmatch('[0-9a-f]{32}', page):
            raise Gap('page')
        data = self.call('GET', page+'/children?page_size=100')
        if data['has_more']:
            raise Gap('overflow')
        for b in data['results']:
            if b['type'] != 'paragraph':
                continue
            text = ''.join(p['plain_text'] for p in b['paragraph']['rich_text'])
            label = text.split(' · ')[0]
            if label.startswith('Pilot '):
                if label in self.blocks:
                    raise Gap('duplicate')
                self.blocks[label] = (b['id'], text)

    def call(self, method, path, payload=None):
        r = requests.request(method, 'https://api.notion.com/v1/blocks/'+path,
                             headers=self.headers, json=payload, timeout=(4, 10),
                             allow_redirects=False)
        if r.status_code != 200:
            raise Gap('report'+str(r.status_code))
        return r.json()

    def write(self, label, body):
        bid, old = self.blocks[label]
        value = label+' · '+body
        if old == value:
            return
        if len(value) > 1950 or not re.fullmatch('[0-9a-f-]{36}', bid):
            raise Gap('block')
        time.sleep(0.4)
        result = self.call('PATCH', bid, {'paragraph': {'rich_text': [
            {'type':'text', 'text':{'content':value}}]}})
        if ''.join(x['plain_text'] for x in result['paragraph']['rich_text']) != value:
            raise Gap('mismatch')


def metrics(counts):
    return ', '.join(f'{k} {v}' for k, v in sorted(counts.items()) if v) or '0 entries'


def active(now):
    return START-DAY <= now.date() < CLOSE or (now.date() == CLOSE and now.hour < 12)


def run(now):
    if not active(now):
        return
    cfg = json.loads(os.environ['PILOT_CONFIG'])
    mapping = cfg['groups']
    if set(mapping) != set(GROUPS) or len(set(mapping.values())) != len(GROUPS):
        raise Gap('scope')
    missing, data = {}, {}
    for group in GROUPS:
        try:
            data[group] = history(group, mapping[group], os.environ['GROUPME_API_KEY'], START-DAY, now)
        except Exception as e:
            missing[group] = str(e) if isinstance(e, Gap) else type(e).__name__
    status = f'{len(data)}/7 sources'
    if missing:
        status += ' · gaps '+', '.join(k+' '+v for k,v in missing.items())
    print('shadow', status, flush=True)
    report = Report(cfg)
    day = START-DAY
    totals = Counter()
    closed = 0
    while day <= min(now.date(), CLOSE-DAY):
        label = 'Pilot '+day.isoformat()
        complete = day < now.date() and (day < now.date()-DAY or now.hour >= 7)
        counts = Counter()
        parts = []
        for group, days in data.items():
            c = days.get(day, Counter())
            counts.update(c)
            if c:
                parts.append(group+' '+metrics(c))
        if not missing:
            if complete and day >= START:
                # Closed totals derive from the same frozen per-group counters.
                previous = report.blocks[label][1]
                if previous.startswith(label+' · Closed ·'):
                    counts = Counter()
                    for field, number in re.findall(r'([A-Za-z]+) ([0-9]+)', previous.split(' · ', 2)[2]):
                        if field != 'across':
                            counts[field] += int(number)
                totals.update(counts)
                closed += 1
            phase = 'Setup' if day < START else 'Closed' if complete else 'Provisional'
            # Preserve attendance and event metadata as observed at day close.
            if not report.blocks[label][1].startswith(label+' · Closed ·'):
                report.write(label, phase+' · '+('; '.join(parts) or '0 entries across seven sources'))
        day += DAY
    if not missing:
        report.write('Pilot totals', f'{closed}/30 days closed · {metrics(totals)}')
    report.write('Pilot heartbeat', now.strftime('%Y-%m-%d %H:%M %Z')+' · '+status+
                 (' · daily results held' if missing else ' · read only'))
    print('shadow report verified', flush=True)
    if missing:
        raise Gap('incomplete')


if __name__ == '__main__':
    try:
        run(datetime.now(LOCAL))
    except Exception as error:
        print('shadow stopped', str(error) if isinstance(error, Gap) else type(error).__name__)
        raise SystemExit(1) from None
