"""Discover and execute ClubExpress's embedded Exago reports over authenticated HTTP.

The initial home-page session check may refresh authentication.
An execution is submitted once; subsequent failures never restart the report.
"""
import copy
import csv
from dataclasses import dataclass
from datetime import date, datetime, time as wall_time
from decimal import Decimal, InvalidOperation
import io
import json
import math
import os
from pathlib import Path
import re
import tempfile
import time
from urllib.parse import urljoin, urlsplit
from uuid import UUID

from bs4 import BeautifulSoup
import requests

from .output import clean


class ReportError(Exception):
    """A report could not be discovered, executed, or downloaded completely."""


DATA_TYPES = {0: 'string', 1: 'date', 2: 'integer', 4: 'number', 5: 'number',
              6: 'number', 7: 'uuid', 8: 'datetime', 9: 'time', 11: 'number', 13: 'boolean'}
RUNNABLE_TYPES = {'advanced', 'express', 'crosstab'}


def assignments(values):
    """Parse CLI NAME=VALUE arguments without losing embedded equals signs."""
    result = {}
    for value in values:
        name, separator, text = value.partition('=')
        if not separator or not name:
            raise ValueError('Report arguments must be NAME=VALUE, e.g. SinceDate=2026-10-01')
        if name in result:
            raise ValueError(f'Duplicate report parameter: {clean(name)}')
        result[name] = text
    return result


def positive_timeout(value):
    value = float(value)
    if not math.isfinite(value) or value <= 0:
        raise ValueError('Report timeout must be a finite number greater than zero')
    return value


def _json(value, context):
    try:
        return json.loads(value)
    except (TypeError, ValueError) as exc:
        raise ReportError(f'Invalid JSON in {context}') from exc


def parse_inventory(soup, delimiter='\\'):
    tree = soup.select_one('[id$="_ReportsTree_TreeContent"]')
    if tree is None:
        raise ReportError('ClubExpress report tree was not found')
    reports = []
    seen = set()
    for leaf in tree.select('span[data-leaf="1"][data-contentid][data-reporttype]'):
        ident = leaf['data-contentid']
        if ident in seen:
            raise ReportError('Duplicate report ID in ClubExpress report tree')
        seen.add(ident)
        folders = []
        for parent in leaf.parents:
            if parent is tree:
                break
            if 'wrTrFolder' in parent.get('class', []):
                label = parent.select_one(':scope > .wrTrHighlightContainer > .wrTrNodeTextHighlightContainer > span[data-contentid]')
                if label is None:
                    raise ReportError('Cannot determine report folder path')
                folders.append(label.get_text(strip=True))
        name = leaf.get_text(strip=True)
        reports.append({'id': ident, 'name': name,
                        'path': delimiter.join([*reversed(folders), name]),
                        'type': leaf['data-reporttype'], '_udf': leaf.get('data-udf')})
    return sorted(reports, key=lambda r: (r['path'].casefold(), r['id']))


def resolve_report(reports, name):
    """Accept a full path, UUID, or unique exact basename; never fuzzy-match."""
    matches = [r for r in reports if name in (r['id'], r['path'])]
    if not matches:
        matches = [r for r in reports if r['name'] == name]
    if not matches:
        raise ValueError(f'Report not found: {clean(name)}. Use club report ls.')
    if len(matches) != 1:
        paths = ', '.join(clean(r['path']) for r in matches)
        raise ValueError(f'Ambiguous report name; use a full path or ID: {paths}')
    return matches[0]


def _parameter_value(value, kind, name):
    """Use unambiguous, culture-independent scalar representations."""
    if not isinstance(value, str):
        raise ValueError(f'Report parameter {clean(name)} must be supplied as text')
    try:
        if kind == 'string':
            return value
        if kind == 'date':
            if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
                raise ValueError()
            return date.fromisoformat(value).isoformat()
        if kind == 'datetime':
            if not re.fullmatch(r'\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(?::\d{2})?', value):
                raise ValueError()
            return datetime.fromisoformat(value).isoformat(sep=' ', timespec='seconds')
        if kind == 'time':
            if not re.fullmatch(r'\d{2}:\d{2}(?::\d{2})?', value):
                raise ValueError()
            return wall_time.fromisoformat(value).isoformat(timespec='seconds')
        if kind == 'integer':
            if not re.fullmatch(r'[+-]?\d+', value):
                raise ValueError()
            return str(int(value))
        if kind == 'number':
            number = Decimal(value)
            if not number.is_finite():
                raise ValueError()
            return str(number)
        if kind == 'boolean':
            if value.lower() not in {'true', 'false'}:
                raise ValueError()
            return '1' if value.lower() == 'true' else '0'
        if kind == 'uuid':
            return str(UUID(value))
    except (ValueError, InvalidOperation) as exc:
        hint = ' (YYYY-MM-DD)' if kind == 'date' else ''
        raise ValueError(f'Parameter {clean(name)} requires {kind}{hint}') from exc
    raise ValueError(f'Unsupported type for report parameter {clean(name)}')


def parameter_specs(data):
    result = []
    parameters = data.get('Parameters') or {}
    values = parameters.get('Values', [])
    if not isinstance(values, list):
        raise ReportError('Invalid report parameter metadata')
    names = set()
    for parameter in values:
        name = parameter.get('Name')
        if not isinstance(name, str) or not name or name in names:
            raise ReportError('Missing or duplicate report parameter name')
        names.add(name)
        kind = DATA_TYPES.get(parameter.get('DataType'), 'unsupported')
        supported = kind != 'unsupported' and not any(parameter.get(k) for k in (
            'IsMultiValue', 'ShowDropdown', 'DependentParameters'))
        result.append({'name': name, 'type': kind, 'prompt': parameter.get('Description') or name,
                       'required': True, 'saved_default': parameter.get('DisplayValue', parameter.get('Value')),
                       'supported': supported})
    if data.get('ShowParameters') and not result:
        raise ReportError('Report has parameter prompts but no parameter metadata')
    return result


def bind_parameters(data, supplied):
    """Require explicit values for prompts, including prompts with saved defaults."""
    specs = parameter_specs(data)
    names = {p['name'] for p in specs}
    unknown = supplied.keys() - names
    if unknown:
        raise ValueError('Unknown report parameter(s): ' + ', '.join(clean(n) for n in sorted(unknown)))
    missing = names - supplied.keys()
    if missing:
        raise ValueError('Missing report parameter(s): ' + ', '.join(clean(n) for n in sorted(missing))
                         + '. Use club report show NAME to inspect parameters.')
    unsupported = [s['name'] for s in specs if not s['supported']]
    if unsupported:
        raise ValueError('Unsupported report parameter(s) (dropdown, dependent, multi-value, or type): '
                         + ', '.join(clean(n) for n in unsupported))
    normalized = {s['name']: _parameter_value(supplied[s['name']], s['type'], s['name']) for s in specs}
    parameters = copy.deepcopy(data.get('Parameters') or {'Values': [], 'Reports': []})
    for parameter in parameters.get('Values', []):
        value = normalized[parameter['Name']]
        parameter.update(Value=value + ' 00:00:00.000' if parameter['DataType'] == 1 else value,
                         DisplayValue=value, Values=[value], IsAssignedValue=True)
    report_parameters = copy.deepcopy(data.get('reportLevelParameters') or [])
    for parameter in report_parameters:
        if parameter['Id'] in normalized:
            value = normalized[parameter['Id']]
            parameter.update(Value=value, Values=[value])
    return parameters, report_parameters


def csv_shape(content):
    """Validate a complete, rectangular CSV without coercing values or changing bytes."""
    if not content:
        return 0, []
    encoding = 'utf-16' if content.startswith((b'\xff\xfe', b'\xfe\xff')) else 'utf-8-sig'
    try:
        reader = csv.reader(io.StringIO(content.decode(encoding), newline=''), strict=True)
        columns = next(reader, [])
        count = 0
        for row in reader:
            if len(row) != len(columns):
                raise ReportError('Report CSV contains rows with inconsistent column counts')
            count += 1
        if not columns or not any(columns):
            raise ReportError('Report CSV has no header')
        return count, columns
    except (UnicodeError, csv.Error) as exc:
        raise ReportError('Invalid CSV returned by ClubExpress') from exc


@dataclass
class ReportResult:
    report: dict
    content: bytes
    rows: int
    columns: list
    elapsed_seconds: float

    def summary(self, destination):
        return {'report': self.report['path'], 'report_id': self.report['id'], 'format': 'csv',
                'rows': self.rows, 'columns': self.columns, 'bytes': len(self.content),
                'elapsed_seconds': round(self.elapsed_seconds, 3), 'file': str(destination)}

    def write(self, path):
        """Publish only a fully downloaded, validated CSV, with private permissions."""
        path = Path(path).expanduser()
        # Unlike state files, a misspelled output directory should be an error.
        fd, temporary = tempfile.mkstemp(prefix='.club-report-', dir=path.parent)
        try:
            with os.fdopen(fd, 'wb') as stream:
                stream.write(self.content)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
        return self.summary(path)


class Reports:
    def __init__(self, client, *, clock=time.monotonic, sleep=time.sleep):
        self.client = client
        self.clock = clock
        self.sleep = sleep
        self._reports = None
        self.base = None
        self.settings = None
        self.ajax_settings = None

    def _url(self, base, path):
        target = urljoin(base, path)
        actual, allowed = urlsplit(target), urlsplit(self.client.options.host)
        if (actual.scheme.lower(), actual.netloc.lower()) != (allowed.scheme.lower(), allowed.netloc.lower()):
            raise ReportError('Unexpected reporting URL outside the configured ClubExpress host')
        return target

    def _get(self, url, *, params=None, timeout=30):
        for _ in range(6):
            url = self._url(self.client.options.host, url)
            response = self.client.session.get(url, params=params, timeout=timeout, allow_redirects=False)
            if response.is_redirect:
                location = response.headers.get('Location')
                if not location:
                    raise ReportError('Reporting redirect has no destination')
                url = self._url(response.url, location)
                params = None
                continue
            response.raise_for_status()
            return response
        raise ReportError('Too many reporting redirects')

    def _open(self):
        if self._reports is not None:
            return
        # Authenticate against the ordinary home page: lack of report permission is
        # not evidence of an expired login, and should not trigger another login.
        self.client.check()
        landing = self._get(self.client._url(122) + '&actr=3')
        soup = BeautifulSoup(landing.text, 'html.parser')
        iframe = soup.select_one('iframe#report_container[src]')
        if iframe is None:
            raise ReportError('Ad Hoc Reporting is unavailable for this ClubExpress account')
        response = self._get(self._url(landing.url, iframe['src']))
        soup = BeautifulSoup(response.text, 'html.parser')
        element = soup.select_one('#WebReportsCtrl_wrSettings[value]')
        if element is None:
            raise ReportError('ClubExpress reporting session was not initialized')
        settings = _json(element['value'], 'reporting settings')
        if not isinstance(settings, dict) or not all(settings.get(k) is not None for k in ('TempPath', 'Language', 'SessionNum')):
            raise ReportError('Incomplete ClubExpress reporting settings')
        self.base = response.url
        self.settings = settings
        self.ajax_settings = {k: settings.get(k) for k in (
            'Language', 'SessionNum', 'ShowErrorDetail', 'IsAdmin', 'IsExceptionServerEvent')}
        self.ajax_settings.update(BrowserType='Firefox', DevicePixelRatio=1)
        for selector, name in [('#wrAntiForgeryTokenInput', 'AntiForgeryToken'),
                               ('#WebReportsCtrl_wrSecurityToken', 'SecurityToken')]:
            token = soup.select_one(selector)
            if token and token.get('value'):
                self.ajax_settings[name] = token['value']
        self._reports = parse_inventory(soup, settings.get('PathDelimiter') or '\\')

    @staticmethod
    def _typed(name, value, *, array=False):
        return {'className': name, 'value': json.dumps(value), 'isArray': array}

    def _ajax(self, method, *args, timeout=30):
        request_args = [arg if isinstance(arg, dict) and 'className' in arg
                        else {'className': '', 'value': arg, 'isArray': False} for arg in args]
        request_args.append(self._typed('Settings', self.ajax_settings))
        response = self.client.session.post(
            self._url(self.base, 'wrajax/' + method + '.ashx'),
            params={'t': self.settings['TempPath']}, data=json.dumps({'args': request_args}),
            headers={'Content-Type': 'text/plain; charset=utf-8', 'Referer': self.base},
            timeout=timeout, allow_redirects=False)
        if response.is_redirect:
            raise ReportError('Reporting session expired or was redirected; execution was not retried')
        response.raise_for_status()
        result = _json(response.text, 'report response')
        if not isinstance(result, dict) or 'value' not in result:
            raise ReportError('Incomplete response from ClubExpress reporting')
        if result.get('isError') or result.get('isMessage'):
            # Do not expose server diagnostics, SQL, serialized reports, or tokens.
            raise ReportError(f'ClubExpress rejected reporting operation {method}')
        return result['value']

    def list(self):
        self._open()
        reports = [{k: v for k, v in r.items() if not k.startswith('_')} for r in self._reports]
        return {'total': len(reports), 'reports': reports}

    def _load(self, name):
        self._open()
        report = resolve_report(self._reports, name)
        if report['type'] not in RUNNABLE_TYPES:
            raise ValueError(f'Report type {clean(report["type"])} is not supported yet')
        value = self._ajax('Client.BaseExecuteCtrl.LoadCallback', report['path'], 'csv', False, True,
                           report['_udf'], self._typed('Client.ClientJsApiPromptingFilterValueList', None),
                           self._typed('Client.ClientJsApiExecuteReportFiltersList', None),
                           self._typed('Client.ClientJsApiExecuteReportParameterList', None))
        data = value.get('Data') if isinstance(value, dict) else None
        if not isinstance(data, dict) or not isinstance(data.get('ReportInfo'), dict) or not data.get('ReportData'):
            raise ReportError('Missing report execution metadata')
        if data['ReportInfo'].get('Id') != report['id']:
            raise ReportError('Report identity changed while preparing execution')
        return report, data

    def show(self, name):
        report, data = self._load(name)
        info = data['ReportInfo']
        return {**{k: v for k, v in report.items() if not k.startswith('_')},
                'description': info.get('Description', ''), 'csv_allowed': bool(info.get('AllowCsv')),
                'execution_allowed': bool(info.get('IsExecuteAllowed')),
                'prompting_filters': bool(data.get('ShowFilters')),
                'parameters': parameter_specs(data)}

    def run(self, name, parameters=None, *, timeout=120):
        timeout = positive_timeout(timeout)
        started = self.clock()
        report, data = self._load(name)
        if not data['ReportInfo'].get('AllowCsv'):
            raise ValueError('This report does not allow CSV export')
        if not data['ReportInfo'].get('IsExecuteAllowed'):
            raise ReportError('ClubExpress does not currently allow this report to execute')
        if data.get('ShowFilters'):
            raise ValueError('Reports with prompting filters are not supported yet; named parameters are supported')
        bound, report_parameters = bind_parameters(data, parameters or {})
        deadline = self.clock() + timeout

        def remaining():
            seconds = deadline - self.clock()
            if seconds <= 0:
                raise ReportError('Report execution timed out')
            return min(30, seconds)

        try:
            execution = self._ajax(
                'Callbacks.Execute.StartExecute', data['ReportData'], None, None,
                self._typed('Client.ClientParameterValueList', bound), 'csv', True,
                self._typed('Client.ClientReportAdjustments', None),
                self._typed('Client.ClientJsApiExecuteReportFiltersList', None),
                self._typed('Client.ClientJsApiPromptingFilterValueList', None),
                self._typed('Client.ClientJsApiExecuteReportParameterList', None),
                self._typed('Client.ClientReportLevelParameter', report_parameters, array=True), timeout=remaining())
        except requests.RequestException as exc:
            raise ReportError('Report start request failed; it may still be running. The request was not retried.') from exc
        eid = execution.get('ExecutionId') if isinstance(execution, dict) else None
        if not isinstance(eid, str) or not eid:
            raise ReportError('Report execution returned no execution ID; the request was not retried')
        try:
            while True:
                status = self._ajax('Callbacks.Execute.GetStatus', self.settings.get('EncryptedTempPath'), eid,
                                    self.settings.get('TempCloudServiceType') != 'None' or self.settings.get('WebFarmSupport') == 1,
                                    timeout=remaining())
                if not isinstance(status, dict) or not isinstance(status.get('phase'), int):
                    raise ReportError('Invalid report execution status')
                if status.get('rowOverflow'):
                    raise ReportError('Report exceeded the server row limit; refusing truncated results')
                phase = status['phase']
                if phase == 5:  # NothingQualified: no export file exists.
                    return ReportResult(report, b'', 0, [], self.clock() - started)
                if phase in (6, 7, 9, 10) or status.get('jobStatus') == 5:
                    raise ReportError('ClubExpress report execution failed or was canceled')
                if phase == 4:  # Success
                    break
                if phase not in (-1, 0, 1, 2, 3, 8):
                    raise ReportError('Unknown report execution phase')
                self.sleep(min(.5, remaining()))
            self._ajax('Callbacks.Execute.TransmitExecution', eid, timeout=remaining())
            response = self._get(self._url(self.base, 'ExecuteExport.aspx'), params={
                'eid': eid, 'bt': 'Firefox', 'l': self.settings['Language'], 'sn': self.settings['SessionNum']},
                timeout=remaining())
            if response.headers.get('Content-Type', '').split(';')[0].lower() not in ('text/csv', 'application/csv'):
                raise ReportError('Expected a CSV export, received another response (possibly an expired session)')
            content = response.content
            count, columns = csv_shape(content)
            return ReportResult(report, content, count, columns, self.clock() - started)
        except BaseException:
            # Cancellation is best effort, never an execution retry.
            try:
                self._ajax('Callbacks.Execute.Cancel', eid, timeout=10)
            except Exception:
                pass
            raise
