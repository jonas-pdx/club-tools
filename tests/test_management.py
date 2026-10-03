import io
from contextlib import nullcontext
import json
from datetime import date
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import requests
import yaml
from club.cli import parser, main
from club.forms import form_fields
from club.event_manager import EventManager, EventManagementError, parse_rows
from club.quick_events import parse_datetime, QuickEvents, set_time, P
from club.output import render


class ManagementTests(unittest.TestCase):
    def test_form_successful_controls(self):
        html = '''<input name="__VIEWSTATE" type="hidden" value="abc"><input type="checkbox" name="off"><input type="checkbox" name="on" checked><input name="ignored" disabled><textarea name="text">\r\nhello</textarea><select name="choice"><option value="a">A</option><option value="b" selected>B</option></select>'''
        values = form_fields(html)
        self.assertEqual(values['__VIEWSTATE'], 'abc')
        self.assertEqual(values['on'], 'on')
        self.assertNotIn('off', values)
        self.assertNotIn('ignored', values)
        self.assertEqual(values['text'], 'hello')
        self.assertEqual(values['choice'], 'b')

    def test_wall_time_and_same_date_end(self):
        start = parse_datetime('2034-03-14 10:12')
        self.assertEqual(start.hour, 10)
        self.assertEqual(start.minute, 12)
        self.assertIsNone(start.tzinfo)
        end = parse_datetime('11:13', start=start)
        self.assertEqual(end.date(), start.date())
        self.assertEqual(end.hour, 11)
        for invalid in ['garbage', '2034-03-14 10:00:00', '2034-03-14 10:00 +0900', '2034-02-30 10:00', '2034-03-14 24:01']:
            with self.subTest(value=invalid), self.assertRaises(ValueError):
                parse_datetime(invalid)

    def test_time_widget_fields(self):
        fields = {}
        set_time(fields, 'start', parse_datetime('2034-03-14 15:20'))
        self.assertEqual(fields[P+'start_date_text'], '03/14/2034')
        self.assertEqual(fields[P+'start_time_picker'], '2034-03-14-15-20-00')
        self.assertEqual(fields[P+'start_time_picker$dateInput'], '3:20 PM')

    def test_output_formats_and_terminal_escape(self):
        data = {'message': 'Session token valid'}
        for mode in ['json', 'yaml']:
            stream = io.StringIO(); render(data, mode, stream=stream)
            self.assertEqual(yaml.safe_load(stream.getvalue()), data)
        stream = io.StringIO(); render(data, 'color', stream=stream)
        self.assertIn('\033[32m', stream.getvalue())
        stream = io.StringIO(); render({'message': '\033[2Jbad'}, 'text', stream=stream)
        self.assertNotIn('\033', stream.getvalue())

    def test_shared_options_at_every_level(self):
        args = parser().parse_args(['--output','yaml','event','--output','json','ls','--output','color'])
        self.assertEqual(args.output, 'color')
        args = parser().parse_args(['event','add','--title','test','--starts-at','2034-03-14 10:00','--category','admin'])
        self.assertEqual(args.registration, 'optional')
        self.assertFalse(args.show_phone != 'false')

    def test_write_timeout_is_not_retried(self):
        client = Mock()
        client.session.post.side_effect = requests.Timeout()
        with self.assertRaisesRegex(EventManagementError, 'outcome unknown'):
            QuickEvents(client).post('https://example.org', {})
        self.assertEqual(client.session.post.call_count, 1)
        client.login.assert_not_called()

    def test_invalid_add_never_contacts_server(self):
        client = Mock()
        with patch('club.quick_events.file_lock', return_value=nullcontext()), self.assertRaisesRegex(ValueError, 'registration-url'):
            QuickEvents(client).add(title='test',starts_at='2034-03-14 10:00',category='admin',registration='external')
        client.session.get.assert_not_called()

    def test_listing_keeps_full_title_status_and_na(self):
        html = '''<table class="manager-table"><tbody><tr><td>3/14/2034</td><td>Truncated...</td><td>Cancelled</td><td>Admin</td><td>N/A</td><td>0 / -</td><td>Association</td><td>QuickEvent</td><td><a class="view-link" href="/content.aspx?page_id=4002&amp;item_id=12"></a><a class="share-this-link" onclick="openModalPopup('/popup.aspx?page_id=2913&amp;post_title=Full+title', 1, 1)"></a></td></tr></tbody></table>'''
        event = parse_rows(html,'https://example.org')[0]
        self.assertEqual(event['title'], 'Full title')
        self.assertEqual(event['status']['label'], 'Cancelled')
        self.assertIsNone(event['registration']['registrants'])
        self.assertEqual(event['registration']['waitlist']['size'], 0)
        self.assertIsNone(event['registration']['waitlist']['capacity'])

    def test_range_validation_before_request(self):
        client = Mock()
        client._url.return_value = "https://example.org"
        with self.assertRaises(ValueError):
            EventManager(client).list(after=date(2034,3,15),before=date(2034,3,14))
        client.session.get.assert_not_called()

    def test_inventory_pagination_empty_and_incomplete(self):
        import tempfile
        from pathlib import Path
        form = ''.join(f'<div id="ctl00_ctl00_event_{kind}_dropdown_DropDown"><li class="rcbItem">one</li></div>' for kind in ['status','types'])
        def page(ident, next_link=''):
            return f'''<div id="ctl00_ctl00_results_panel"><div class="content-sub-header-2">Search Results (2 events found)</div></div><table class="manager-table"><tbody><tr><td>3/14/2034</td><td>Test {ident}</td><td>Creating</td><td>Admin</td><td>0 / -</td><td>N/A</td><td>Association</td><td>QuickEvent</td><td><a class="view-link" href="/content.aspx?page_id=4002&amp;item_id={ident}"></a></td></tr></tbody></table>{next_link}'''
        def response(text):
            return SimpleNamespace(text=text, status_code=200, raise_for_status=lambda: None)
        with tempfile.TemporaryDirectory() as tmp:
            client = Mock()
            client.options = SimpleNamespace(tokenfile=Path(tmp)/'token',host='https://example.org')
            client._url.return_value = 'https://example.org/content.aspx?page_id=4004'
            client.authenticated.side_effect = lambda operation, accepted: operation()
            client.is_authenticated.return_value = True
            client.session.get.side_effect = [response(form), response(page(2))]
            client.session.post.return_value = response(page(1, '<a href="/content.aspx?page_id=4004&amp;page_number=2">Next</a>'))
            result = EventManager(client).list(after=date(2034,3,14))
            self.assertEqual([e['id'] for e in result['events']], ['1','2'])
            self.assertEqual(result['pages_fetched'], 2)
            client.session.get.side_effect = [response(form)]
            client.session.post.return_value = response(page(1))
            with self.assertRaisesRegex(EventManagementError,'Incomplete'):
                EventManager(client).list(after=date(2034,3,14))
            client.session.get.side_effect = [response(form)]
            client.session.post.return_value = response('<div id="ctl00_ctl00_results_panel">No matching events found.</div>')
            self.assertEqual(EventManager(client).list(after=date(2034,3,14))['total'], 0)

    def test_delete_refuses_mismatched_title(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            client = Mock()
            client.options.tokenfile = Path(tmp)/'token'
            q = QuickEvents(client)
            with patch.object(q, 'get_form', return_value=('url', SimpleNamespace(text='<input name="ctl00$ctl00$title_text" value="Someone else">'))):
                with self.assertRaisesRegex(ValueError,'title does not match'):
                    q.delete('123',expected_title='Our test')
            client.session.post.assert_not_called()

    def test_preserve_script_loaded_rich_description(self):
        from urllib.parse import unquote
        document = '''<input type="hidden" name="ctl00$ctl00$quill_editor$editor_content"><script>function loadQuillText(showCharactersRemaining) { var html = '&lt;p&gt;Keep &lt;strong&gt;this&lt;/strong&gt;&lt;/p&gt;'; loadQuillTextWithHtml(showCharactersRemaining, html); }</script>'''
        fields = form_fields(document)
        self.assertEqual(unquote(fields[P+'quill_editor$editor_content']), '<p>Keep <strong>this</strong></p>')
        self.assertEqual(unquote(fields[P+'quill_editor$plain_text']), 'Keep this')

    def test_notification_without_view_link_is_not_dropped(self):
        document = '''<table class="manager-table"><tbody><tr><td>3/14/2034</td><td>Notification</td><td>Active</td><td>Admin</td><td>N/A</td><td>N/A</td><td>Association</td><td>Notification</td><td><a class="edit-link" href="/content.aspx?page_id=4018&amp;item_id=42"></a></td></tr></tbody></table>'''
        records = parse_rows(document, 'https://example.org')
        self.assertEqual(records[0]['id'], '42')
        self.assertEqual(records[0]['type']['value'], 'notification')
        self.assertIsNone(records[0]['links']['view'])
