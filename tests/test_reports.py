import copy
import csv
import html
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

import requests

from club.cli import main, parser
from club.reports import (Reports, ReportError, ReportResult, assignments, bind_parameters,
                          csv_shape, parse_inventory, positive_timeout, resolve_report)
from bs4 import BeautifulSoup


REPORT_ID = '11111111-1111-1111-1111-111111111111'
SETTINGS = {'TempPath': 'private-session', 'EncryptedTempPath': 'encrypted-session',
            'Language': 'en-us', 'SessionNum': '0', 'PathDelimiter': '\\',
            'TempCloudServiceType': 'None', 'WebFarmSupport': 0}


def leaf(name='Membership Updates Since Date', ident=REPORT_ID, kind='advanced'):
    return ('<div class="wrTrNd wrTrLf"><div class="wrTrHighlightContainer">'
            '<div class="wrTrNodeTextHighlightContainer">'
            f'<span data-leaf="1" data-contentid="{ident}" data-reporttype="{kind}" '
            f'data-udf="{{}}">{html.escape(name)}</span></div></div></div>')


def folder(name, children):
    return ('<div class="wrTrNd wrTrFolder"><div class="wrTrHighlightContainer">'
            '<div class="wrTrNodeTextHighlightContainer">'
            f'<span data-contentid="folder-{name}">{html.escape(name)}</span></div></div>'
            '<div class="wrTrLv"><div class="wrTrEmptyFolderChildNode">(Empty)</div>'
            f'{children}</div></div>')


def home(children=None):
    if children is None:
        children = folder('Reports', leaf())
    return (f'<input id="WebReportsCtrl_wrSettings" value="{html.escape(json.dumps(SETTINGS))}">'
            '<input id="wrAntiForgeryTokenInput" value="private-csrf">'
            f'<div id="WebReportsCtrl_ReportsTree_TreeContent">{children}</div>')


def load_data():
    return {'ReportInfo': {'Id': REPORT_ID, 'AllowCsv': True, 'IsExecuteAllowed': True,
                           'Description': 'Test report'}, 'ReportData': 'private-report-data',
            'ShowParameters': True, 'ShowFilters': False,
            'Parameters': {'Values': [{'Id': 23, 'Name': 'SinceDate', 'DataType': 1,
                'Description': 'Since date (inclusive)', 'Value': '2020-01-01',
                'DisplayValue': '2020-01-01', 'Values': ['2020-01-01'],
                'IsMultiValue': False, 'ShowDropdown': False, 'DependentParameters': [],
                'Reports': [{'Id': 0}]}], 'Reports': [{'Id': 0, 'Name': 'Reports\\Membership Updates Since Date'}]},
            'reportLevelParameters': [{'Id': 'SinceDate', 'DataType': 1, 'Value': '2020-01-01',
                                      'Values': ['2020-01-01'], 'Prompt': True}]}


def response(body, url, status=200, content_type='text/html', **headers):
    r = requests.Response()
    r.status_code = status
    r.url = url
    r.headers.update({'Content-Type': content_type, **headers})
    r._content = body.encode() if isinstance(body, str) else body
    r.encoding = 'utf-8'
    return r


class ExagoSession:
    """Synthetic wire responses, with no real member data or authentication tokens."""
    def __init__(self):
        self.data = load_data()
        self.home_html = home()
        self.calls = []
        self.phases = [1, 4]
        self.download = b'AGAID,FirstName\r\n23,"A, B"\r\n'
        self.content_type = 'application/csv'
        self.start_error = None
        self.status_extra = {}

    def get(self, url, **kwargs):
        self.calls.append(('GET', url, kwargs))
        if 'content.aspx' in url:
            return response('<iframe id="report_container" src="ExagoHome.aspx?d=private"></iframe>',
                            'https://club.test/reports.aspx')
        if 'ExagoHome.aspx' in url:
            return response(self.home_html, url)
        if 'ExecuteExport.aspx' in url:
            return response(self.download, url, content_type=self.content_type)
        raise AssertionError(url)

    def post(self, url, **kwargs):
        method = urlsplit(url).path.rsplit('/', 1)[-1].removesuffix('.ashx')
        self.calls.append((method, url, kwargs))
        if method == 'Client.BaseExecuteCtrl.LoadCallback':
            value = {'Data': copy.deepcopy(self.data)}
        elif method == 'Callbacks.Execute.StartExecute':
            if self.start_error:
                raise self.start_error
            value = {'ExecutionId': 'execution-1'}
        elif method == 'Callbacks.Execute.GetStatus':
            phase = self.phases.pop(0) if len(self.phases) > 1 else self.phases[0]
            value = {'phase': phase, 'jobStatus': 0, 'rowOverflow': False, **self.status_extra}
        elif method in {'Callbacks.Execute.TransmitExecution', 'Callbacks.Execute.Cancel'}:
            value = None
        else:
            raise AssertionError(method)
        return response(json.dumps({'value': value, 'isError': False}), url, content_type='application/json')


class Clock:
    def __init__(self):
        self.now = 0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.session = ExagoSession()
        self.client = Mock(options=SimpleNamespace(host='https://club.test'), session=self.session)
        self.client._url.return_value = 'https://club.test/content.aspx?club_id=454497&page_id=122'
        self.clock = Clock()
        self.reports = Reports(self.client, clock=self.clock, sleep=self.clock.sleep)

    def methods(self):
        return [c[0] for c in self.session.calls]

    def test_nested_discovery_and_ambiguous_names(self):
        tree = home(folder('Reports', folder('Nested', leaf('Same'))) + folder('Other', leaf('Same', 'second')))
        rows = parse_inventory(BeautifulSoup(tree, 'html.parser'))
        self.assertEqual([r['path'] for r in rows], ['Other\\Same', 'Reports\\Nested\\Same'])
        with self.assertRaisesRegex(ValueError, 'Ambiguous'):
            resolve_report(rows, 'Same')
        self.assertEqual(resolve_report(rows, REPORT_ID)['path'], 'Reports\\Nested\\Same')
        self.assertEqual(resolve_report(rows, 'Other\\Same')['id'], 'second')
        with self.assertRaisesRegex(ValueError, 'not found'):
            resolve_report(rows, 'sam')

    def test_empty_tree_and_missing_tree_are_distinct(self):
        self.assertEqual(parse_inventory(BeautifulSoup(home(''), 'html.parser')), [])
        with self.assertRaises(ReportError):
            parse_inventory(BeautifulSoup('<a>Login</a>', 'html.parser'))

    def test_list_and_show_hide_execution_secrets(self):
        listing = self.reports.list()
        self.assertEqual(listing['total'], 1)
        self.assertNotIn('_udf', listing['reports'][0])
        detail = self.reports.show(REPORT_ID)
        self.assertEqual(detail['parameters'][0]['name'], 'SinceDate')
        self.assertTrue(detail['parameters'][0]['required'])
        self.assertNotIn('private-', json.dumps(detail))
        self.client.check.assert_called_once()
        self.assertNotIn('Callbacks.Execute.StartExecute', self.methods())

    def test_run_binds_date_in_both_parameter_lists_and_preserves_csv(self):
        result = self.reports.run('Membership Updates Since Date', {'SinceDate': '2026-10-01'})
        self.assertEqual(result.rows, 1)
        self.assertEqual(result.columns, ['AGAID', 'FirstName'])
        self.assertEqual(result.content, self.session.download)
        call = next(c for c in self.session.calls if c[0] == 'Callbacks.Execute.StartExecute')
        args = json.loads(call[2]['data'])['args']
        values = json.loads(args[3]['value'])['Values'][0]
        self.assertEqual(values['Value'], '2026-10-01 00:00:00.000')
        self.assertEqual(values['Values'], ['2026-10-01'])
        self.assertEqual(json.loads(args[10]['value'])[0]['Value'], '2026-10-01')
        self.assertEqual(self.session.data['Parameters']['Values'][0]['Value'], '2020-01-01')
        self.assertEqual(self.methods().count('Callbacks.Execute.StartExecute'), 1)
        self.assertNotIn('Callbacks.Execute.Cancel', self.methods())
        self.assertTrue(all('Save' not in method and 'Schedule' not in method for method in self.methods()))

    def test_parameterless_report(self):
        self.session.data.update(ShowParameters=False, Parameters={'Values': [], 'Reports': []}, reportLevelParameters=[])
        self.assertEqual(self.reports.run(REPORT_ID).rows, 1)

    def test_bad_parameters_never_execute(self):
        for params in [{}, {'since': '2026-10-01'}, {'SinceDate': '2026-02-30'},
                       {'SinceDate': '2026-10-01 00:00'}, {'SinceDate': '20261001'}]:
            with self.subTest(params=params), self.assertRaises(ValueError):
                self.reports.run(REPORT_ID, params)
        self.assertNotIn('Callbacks.Execute.StartExecute', self.methods())

    def test_scalar_types_and_invalid_values(self):
        for kind, value, expected in [(0, 'a=b', 'a=b'), (2, '-2', '-2'), (5, '1.25', '1.25'),
                                       (13, 'true', '1'), (8, '2026-10-01T14:30', '2026-10-01 14:30:00'),
                                       (9, '14:30', '14:30:00')]:
            data = load_data(); data['Parameters']['Values'][0]['DataType'] = kind
            bound, _ = bind_parameters(data, {'SinceDate': value})
            self.assertEqual(bound['Values'][0]['Value'], expected)
        for kind, value in [(2, '2.5'), (5, 'NaN'), (13, 'yes'), (8, '2026-10-01T14:30Z')]:
            data = load_data(); data['Parameters']['Values'][0]['DataType'] = kind
            with self.assertRaises(ValueError):
                bind_parameters(data, {'SinceDate': value})

    def test_unsupported_prompts_and_types_fail_before_execution(self):
        for flag in ['IsMultiValue', 'ShowDropdown', 'DependentParameters']:
            self.session.data = load_data(); self.session.data['Parameters']['Values'][0][flag] = True
            with self.assertRaisesRegex(ValueError, 'Unsupported report parameter'):
                self.reports.run(REPORT_ID, {'SinceDate': '2026-10-01'})
        self.session.data = load_data(); self.session.data['ShowFilters'] = True
        with self.assertRaisesRegex(ValueError, 'prompting filters'):
            self.reports.run(REPORT_ID, {'SinceDate': '2026-10-01'})
        self.assertNotIn('Callbacks.Execute.StartExecute', self.methods())

    def test_missing_csv_permission_and_identity_mismatch(self):
        self.session.data['ReportInfo']['AllowCsv'] = False
        with self.assertRaisesRegex(ValueError, 'CSV'):
            self.reports.run(REPORT_ID, {'SinceDate': '2026-10-01'})
        self.session.data['ReportInfo']['Id'] = 'wrong'
        with self.assertRaisesRegex(ReportError, 'identity'):
            self.reports.show(REPORT_ID)

    def test_cross_origin_reporting_iframe_rejected(self):
        original_get = self.session.get
        def get(url, **kwargs):
            if 'content.aspx' in url:
                return response('<iframe id="report_container" src="https://evil.test"></iframe>', url)
            return original_get(url, **kwargs)
        self.session.get = get
        with self.assertRaisesRegex(ReportError, 'outside'):
            self.reports.list()
        self.assertEqual(self.session.calls, [])

    def test_empty_results_do_not_download_nonexistent_file(self):
        self.session.phases = [5]
        result = self.reports.run(REPORT_ID, {'SinceDate': '2099-01-01'})
        self.assertEqual((result.rows, result.content), (0, b''))
        self.assertNotIn('Callbacks.Execute.TransmitExecution', self.methods())
        self.assertNotIn('Callbacks.Execute.Cancel', self.methods())

    def test_start_timeout_is_not_retried(self):
        self.session.start_error = requests.Timeout()
        with self.assertRaisesRegex(ReportError, 'may still be running'):
            self.reports.run(REPORT_ID, {'SinceDate': '2026-10-01'})
        self.assertEqual(self.methods().count('Callbacks.Execute.StartExecute'), 1)
        self.client.login.assert_not_called()

    def test_timeout_cancels_once_without_restarting(self):
        self.session.phases = [1]
        with self.assertRaisesRegex(ReportError, 'timed out'):
            self.reports.run(REPORT_ID, {'SinceDate': '2026-10-01'}, timeout=1)
        self.assertEqual(self.methods().count('Callbacks.Execute.StartExecute'), 1)
        self.assertEqual(self.methods().count('Callbacks.Execute.Cancel'), 1)

    def test_server_error_overflow_and_non_csv_are_failures(self):
        for phase, extra, mime in [(6, {}, 'application/csv'), (4, {'rowOverflow': True}, 'application/csv'),
                                   (4, {}, 'text/html'), (93, {}, 'application/csv')]:
            with self.subTest(phase=phase, extra=extra, mime=mime):
                self.session.phases = [phase]; self.session.status_extra = extra; self.session.content_type = mime
                with self.assertRaises(ReportError):
                    self.reports.run(REPORT_ID, {'SinceDate': '2026-10-01'})
        self.assertEqual(self.methods().count('Callbacks.Execute.Cancel'), 4)

    def test_cancel_on_interruption(self):
        self.reports.sleep = Mock(side_effect=KeyboardInterrupt)
        with self.assertRaises(KeyboardInterrupt):
            self.reports.run(REPORT_ID, {'SinceDate': '2026-10-01'})
        self.assertIn('Callbacks.Execute.Cancel', self.methods())

    def test_csv_validation_and_atomic_private_file(self):
        content = 'id,name\r\n1,"comma, and\nnewline"\r\n'.encode()
        self.assertEqual(csv_shape(content), (1, ['id', 'name']))
        self.assertEqual(csv_shape('id,name\r\n'.encode('utf-16')), (0, ['id', 'name']))
        for invalid in [b'a,b\n1\n', b'a,b\n"unclosed', b'\xffbad']:
            with self.assertRaises(ReportError):
                csv_shape(invalid)
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder)/'result.csv'; target.write_text('old')
            result = ReportResult({'id': REPORT_ID, 'path': 'Reports\\Test'}, content, 1, ['id','name'], 1.25)
            with patch('club.reports.os.replace', side_effect=OSError('failed')):
                with self.assertRaises(OSError):
                    result.write(target)
            self.assertEqual(target.read_text(), 'old')
            self.assertEqual(list(Path(folder).iterdir()), [target])
            result.write(target)
            self.assertEqual(target.read_bytes(), content)
            self.assertEqual(target.stat().st_mode & 0o777, 0o600)

    def test_cli_arguments_and_machine_output(self):
        args = parser().parse_args(['report','run','Membership Updates Since Date','SinceDate=2026-10-01','--out','x.csv'])
        self.assertEqual(assignments(args.parameters), {'SinceDate': '2026-10-01'})
        self.assertEqual(assignments(['Label=a=b']), {'Label': 'a=b'})
        for invalid in [['SinceDate'], ['=value'], ['x=1','x=2']]:
            with self.assertRaises(ValueError): assignments(invalid)
        for invalid in ['0', '-1', 'NaN', 'inf']:
            with self.assertRaises(ValueError): positive_timeout(invalid)
        with patch('club.cli.ClubClient', return_value=self.client), patch('club.cli.load_options', return_value=SimpleNamespace(output='json')):
            stdout = io.StringIO()
            with patch('sys.stdout', stdout):
                self.assertEqual(main(['report','ls']), 0)
            self.assertEqual(json.loads(stdout.getvalue())['total'], 1)

    def test_cli_stdout_contains_only_csv(self):
        binary = io.BytesIO()
        stdout = io.TextIOWrapper(binary, encoding='utf-8')
        with patch('club.cli.ClubClient', return_value=self.client), patch('club.cli.load_options', return_value=SimpleNamespace(output='json')), patch('sys.stdout', stdout):
            self.assertEqual(main(['report','run',REPORT_ID,'SinceDate=2026-10-01']), 0)
            stdout.flush()
            self.assertEqual(binary.getvalue(), self.session.download)

    def test_cli_failure_does_not_touch_output_file(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder)/'existing.csv'; target.write_text('keep')
            self.session.content_type = 'text/html'
            with patch('club.cli.ClubClient', return_value=self.client), patch('club.cli.load_options', return_value=SimpleNamespace(output='json')), patch('sys.stderr', io.StringIO()):
                self.assertEqual(main(['report','run',REPORT_ID,'SinceDate=2026-10-01','--out',str(target)]), 1)
            self.assertEqual(target.read_text(), 'keep')

    def test_cli_interrupt_returns_130_and_closes_session(self):
        with patch('club.cli.ClubClient', return_value=self.client), patch('club.cli.load_options', return_value=SimpleNamespace(output='json')), patch('club.cli.Reports.run', side_effect=KeyboardInterrupt), patch('sys.stderr', io.StringIO()) as stderr:
            self.assertEqual(main(['report','run',REPORT_ID,'SinceDate=2026-10-01']), 130)
            self.assertEqual(stderr.getvalue(), 'Interrupted\n')
        self.client.close.assert_called_once()


if __name__ == '__main__':
    unittest.main()
