"""Shared rendering for every successful CLI response."""
import json
import os
import re
import sys
import yaml


def clean(value):
    # Never let remote event text inject terminal control sequences.
    return re.sub(r'[\x00-\x1f\x7f-\x9f]', ' ', str(value))


def render(data, mode='text', *, stream=None):
    stream = stream or sys.stdout
    if mode == 'json':
        print(json.dumps(data, ensure_ascii=False, indent=2), file=stream)
        return
    if mode == 'yaml':
        print(yaml.safe_dump(data, sort_keys=False, allow_unicode=True), end='', file=stream)
        return
    color = mode == 'color' or (stream.isatty() and os.environ.get('TERM') != 'dumb' and 'NO_COLOR' not in os.environ)
    def highlight(text, code='36'):
        text = clean(text)
        return f'\033[{code}m{text}\033[0m' if color else text
    if 'message' in data:
        print(highlight(data['message'], '32'), file=stream)
    elif 'documents' in data:
        print(highlight(f"{data['total']} documents in {len(data['folders'])} folders", '1'), file=stream)
        for doc in data['documents']:
            print(highlight(doc['id']) + '  ' + highlight(doc['title'], '1'), file=stream)
            print('  ' + clean(' / '.join(doc['folder_path'])) + '  ' + clean(doc['visibility']) +
                  '  ' + clean(doc['format']) + '  Downloads: ' + clean(doc['downloads']), file=stream)
    elif 'posts' in data:
        print(highlight(f"{data['total']} posts in {len(data['blogs'])} blogs", '1'), file=stream)
        for post in data['posts']:
            print(f"{highlight(post['published_date'] or post['status'])}  {highlight(post['title'], '1')}", file=stream)
            print('  ' + clean(post['blog_title']) + '  Blog: ' + clean(post['blog_id']) +
                  '  Post: ' + clean(post['id']) + '  ' + clean(post['status']) +
                  '  ' + clean(post['blog_visibility']), file=stream)
            print('  ' + clean(post['url']), file=stream)
    elif 'reports' in data:
        print(highlight(f"{data['total']} reports", '1'), file=stream)
        for report in data['reports']:
            print(f"{highlight(report['path'], '1')}  [{clean(report['type'])}]", file=stream)
            print('  ID: ' + clean(report['id']), file=stream)
    elif 'events' in data:
        print(highlight(f"{data['total']} events", '1'), file=stream)
        for event in data['events']:
            print(f"{highlight(event['date']['start'])}  {highlight(event['title'], '1')}", file=stream)
            print('  ' + ' · '.join(clean(v) for v in [event['status']['label'], event['type']['label'], event['category']['name'], event['chapter']['raw']]), file=stream)
            print(f"  Registrants/capacity: {clean(event['registration']['raw'])}  Waitlist/cap: {clean(event['registration']['waitlist']['raw'])}  ID: {event['id']}", file=stream)
            if event['links']['view']:
                print('  '+clean(event['links']['view']), file=stream)
    else:
        # Nested details use readable, indented key/value text.
        text = yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
        for line in text.splitlines():
            key, separator, value = line.partition(':')
            print(highlight(key, '36') + separator + clean(value) if separator else clean(line), file=stream)
