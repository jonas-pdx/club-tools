"""Successful HTML form controls, including current ASP.NET state."""
import ast
import html as html_module
import re
from urllib.parse import quote
from bs4 import BeautifulSoup
from .session import ClubClient


def form_fields(html):
    soup = BeautifulSoup(html, 'html.parser')
    fields = ClubClient._form_fields(html)
    for tag in soup.select('input[name], select[name], textarea[name]'):
        kind = tag.get('type', '').lower()
        if tag.has_attr('disabled') or kind in {'submit', 'button', 'file', 'reset'}:
            continue
        if kind in {'checkbox', 'radio'} and not tag.has_attr('checked'):
            continue
        if tag.name == 'select':
            option = tag.select_one('option[selected]') or tag.select_one('option')
            value = option.get('value', option.text) if option else ''
        elif tag.name == 'textarea':
            value = tag.text.removeprefix('\r\n').removeprefix('\n')
        else:
            value = tag.get('value', 'on' if kind == 'checkbox' else '')
        fields[tag['name']] = value
    # CE populates Quill from a quoted JS string only after page load. Preserve it
    # when posting a form outside a browser; hidden fields alone would erase it.
    editor_key = 'ctl00$ctl00$quill_editor$editor_content'
    if editor_key in fields:
        match = re.search(r"function loadQuillText\([^)]*\)\s*\{\s*var html = ('(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\");", html)
        if match:
            try:
                content = html_module.unescape(ast.literal_eval(match[1]))
            except (ValueError, SyntaxError) as exc:
                raise ValueError('Cannot preserve QuickEvent description') from exc
            fields[editor_key] = quote(content, safe=" ~!*'()-._")
            fields['ctl00$ctl00$quill_editor$plain_text'] = quote(BeautifulSoup(content, 'html.parser').get_text().strip(), safe="~!*'()-._")
        elif not fields[editor_key]:
            raise ValueError('QuickEvent description control changed; cannot preserve its content')
    return fields
