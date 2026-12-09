import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import requests

from club.chapter_manager import ChapterManager, FIELDS, P, parse_inventory
from club.chapters import ChapterCache, ChapterError
from club.config import Options
from club.session import ClubClient
from club.forms import form_fields
from club.cli import main


def editor(name='Example', *, new=False):
    controls = ''.join(f'<input name="{P+field}" value="{name if key=="name" else ""}" maxlength="{50 if key=="name" else 500}" id="ctl00_{field}">' for key,field in FIELDS.items() if key != 'state')
    return ('<script>var userLoggedIn = True;</script>'+controls+
        '<input name="__VIEWSTATE" value="state"><input name="ctl00$hidden_subgroup_level" value="3">'
        '<input name="ctl00$notes_text" value="Private note"><input type="checkbox" name="ctl00$notices_checkbox" checked>'
        '<input type="checkbox" name="ctl00$approval_check"><input type="checkbox" name="ctl00$create_channel_checkbox">'
        '<select name="ctl00$parent_subgroup_dropdown"><option value="11" selected>Texas</option></select>'
        '<select name="ctl00$status_dropdown"><option value="0" selected>Pending</option></select>'
        '<select name="ctl00$committee_dropdown"><option value="0" selected>None</option><option value="-1">Create</option></select>'
        '<select name="ctl00$account_dropdown" id="ctl00_account_dropdown"><option value="1" selected>Master Membership Dues</option><option value="-1">Create</option></select>'
        '<select name="ctl00$address_panel$state_dropdown"><option value="TX" selected>Texas</option></select>')


def response(html, page='382', ident='42'):
    r=requests.Response();r.status_code=200;r._content=html.encode();r.url=f'https://www.example.org/popup.aspx?page_id={page}&club_id=454497&item_id={ident}&action=edit';return r


def node(ident, level, parent=None, name='Example'):
    return {'id':ident,'parent_id':parent,'level':level,'label':f'{name} ({ident})'}

BASE={'454497':node('454497','level1Menu',name='AGA'),'11':node('11','level2Menu','454497','Texas')}
EXISTING=BASE | {'42':node('42','level3Menu','11')}

class ChapterManagerTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.client=ClubClient(Options(tokenfile=Path(self.temp.name)/'token'))
        self.addCleanup(self.client.close)
        self.manager=ChapterManager(self.client)
        self.manager.cache=ChapterCache(directory=self.temp.name)

    def form(self, html=None):
        html=html or editor()
        return '/popup.aspx?page_id=382&club_id=454497&item_id=42&action=edit', html, form_fields(html)

    def test_update_preserves_omitted_settings_and_internal_id(self):
        with patch.object(self.manager,'inventory',return_value=EXISTING), patch.object(self.manager,'_form',return_value=self.form()), patch.object(self.manager,'_submit') as save, patch.object(self.manager,'_verify',return_value={'id':'42'}) as verify:
            self.assertEqual(self.manager.update('42',description='New description'),{'id':'42'})
            fields=save.call_args.args[1]
            self.assertEqual(fields[P+'notes_text'],'Private note')
            self.assertEqual(fields[P+'notices_checkbox'],'on')
            self.assertNotIn(P+'approval_check',fields)
            self.assertEqual(fields[P+'subgroup_name_text'],'Example')
            self.assertEqual(fields[P+'directory_text'],'New description')
            verify.assert_called_once()
            for ident in ['11','999','../42','0']:
                with self.assertRaises(ValueError):self.manager.update(ident,name='Bad')
            self.assertEqual(save.call_count,1)

    def test_validate_options_before_writing(self):
        for changes in [{},{'status':'Active'},{'name':''},{'name':'a'*51},{'latitude':'1'}, {'latitude':'NaN','longitude':'1'},{'latitude':'91','longitude':'1'},{'url':'javascript:alert(1)'},{'state':'XX'}]:
            with self.subTest(changes=changes), patch.object(self.manager,'inventory',return_value=EXISTING), patch.object(self.manager,'_form',return_value=self.form()), patch.object(self.manager,'_submit') as save:
                with self.assertRaises(ValueError):self.manager.update('42',**changes)
                save.assert_not_called()

    def test_add_uses_existing_account_and_pending_no_related_creation(self):
        with patch.object(self.manager,'inventory',side_effect=[BASE,EXISTING]), patch.object(self.manager,'_form',return_value=self.form()), patch.object(self.manager,'_submit') as save, patch.object(self.manager,'_verify',return_value={'id':'42'}) as verify:
            self.assertEqual(self.manager.add(parent='Texas',name='Example'),{'id':'42'})
            fields=save.call_args.args[1]
            self.assertEqual(fields[P+'status_dropdown'],'0')
            self.assertEqual(fields[P+'committee_dropdown'],'0')
            self.assertEqual(fields[P+'account_dropdown'],'1')
            self.assertNotIn(P+'create_channel_checkbox',fields)
            self.assertEqual(verify.call_args.args[0],'42')

    def test_add_duplicate_or_ambiguous_result_never_retries(self):
        with patch.object(self.manager,'inventory',return_value=EXISTING), patch.object(self.manager,'_form',return_value=self.form()), patch.object(self.manager,'_submit') as save:
            with self.assertRaises(ValueError):self.manager.add(parent='11',name='Example')
            save.assert_not_called()
        with patch.object(self.manager,'inventory',side_effect=[BASE,BASE]), patch.object(self.manager,'_form',return_value=self.form()), patch.object(self.manager,'_submit') as save:
            with self.assertRaises(ChapterError):self.manager.add(parent='11',name='Example')
            self.assertEqual(save.call_count,1)

    def test_related_creation_flags_and_wrong_parent_are_refused(self):
        for old,new in [('<input type="checkbox" name="ctl00$create_channel_checkbox">','<input type="checkbox" name="ctl00$create_channel_checkbox" checked>'),('value="0" selected>None','value="-1" selected>None'),('value="1" selected>Master','value="-1" selected>Master')]:
            with patch.object(self.manager,'inventory',return_value=EXISTING), patch.object(self.manager,'_form',return_value=self.form(editor().replace(old,new))), patch.object(self.manager,'_submit') as save:
                with self.assertRaises(ChapterError): self.manager.update('42',description='test')
                save.assert_not_called()
        html=editor().replace('value="11" selected>Texas','value="99" selected>Texas')
        with patch.object(self.manager,'inventory',return_value=BASE), patch.object(self.manager,'_form',return_value=self.form(html)), patch.object(self.manager,'_submit') as save:
            with self.assertRaises(ChapterError):self.manager.add(parent='11',name='New')
            save.assert_not_called()

    def test_editor_rejects_wrong_id_or_group_level(self):
        for r in [response(editor(),ident='99'),response(editor().replace('value="3"','value="2"'))]:
            with patch.object(self.manager,'_read',return_value=r):
                with self.assertRaises(ChapterError):self.manager._form('42','edit')

    def test_save_transport_failure_is_not_retried_and_invalidates_cache(self):
        self.manager.cache.path.write_text('old cache')
        with patch.object(self.client.session,'post',side_effect=requests.Timeout()) as post:
            with self.assertRaises(ChapterError):self.manager._submit('/popup',{})
            self.assertEqual(post.call_count,1)
        self.assertFalse(self.manager.cache.path.exists())

    def test_verification_detects_unrequested_changes(self):
        expected=form_fields(editor())
        html=editor().replace('value="Private note"','value="Changed note"')
        with patch.object(self.manager,'_form',return_value=self.form(html)):
            with self.assertRaisesRegex(ChapterError,'notes_text'):self.manager._verify('42',expected)

    def test_delete_refuses_dependencies_and_checks_admin_inventory(self):
        with patch.object(self.manager,'inventory',side_effect=[EXISTING,BASE]), patch.object(self.manager,'_form',return_value=self.form()), patch.object(self.manager,'_assert_empty'), patch.object(self.client.session,'get',return_value=response('')) as get:
            self.assertTrue(self.manager.delete('42')['deleted'])
            self.assertEqual(get.call_count,1)
            self.assertIn('item_id=42&action=delete',get.call_args.args[0])
            self.assertFalse(get.call_args.kwargs['allow_redirects'])
        with patch.object(self.manager,'inventory',return_value=EXISTING), patch.object(self.manager,'_form',return_value=self.form()), patch.object(self.manager,'_assert_empty',side_effect=ChapterError('has members')), patch.object(self.client.session,'get') as get:
            with self.assertRaises(ChapterError):self.manager.delete('42')
            get.assert_not_called()
        with patch.object(self.manager,'inventory',return_value=EXISTING), patch.object(self.manager,'_form',return_value=self.form()), patch.object(self.manager,'_assert_empty'), patch.object(self.client.session,'get',side_effect=requests.Timeout()) as get:
            with self.assertRaises(ChapterError):self.manager.delete('42')
            self.assertEqual(get.call_count,1)

    def test_dependency_parser_fails_closed(self):
        admin='<table class="manager-table"><th>Administrator</th><tr id="ctl00_administrator_list_footer_row"><td colspan="2">No administrators specified.</td></tr></table>'
        empty='<script>var userLoggedIn = True;</script><input name="ctl00$ctl00$subgroup$subgroup_id" value="42"><div id="ctl00_ctl00_results_panel"><div class="header">Search Results: 0 member(s) found</div></div>'
        with patch.object(self.manager,'_read',side_effect=[response(admin),response('')]), patch.object(self.client.session,'post',return_value=response(empty)):
            self.manager._assert_empty('42')
        for html in [empty.replace('0 member','2 member'),empty.replace('value="42"','value="43"'),empty.replace('Search Results:','Unexpected:')]:
            with patch.object(self.manager,'_read',side_effect=[response(admin),response('')]), patch.object(self.client.session,'post',return_value=response(html)):
                with self.assertRaises(ChapterError):self.manager._assert_empty('42')
        with patch.object(self.manager,'_read',return_value=response(admin.replace('</table>','<td>Person</td></table>'))), patch.object(self.client.session,'post') as post:
            with self.assertRaises(ChapterError):self.manager._assert_empty('42')
            post.assert_not_called()

    def test_live_empty_member_markup(self):
        admin='<table class="manager-table"><tr id="ctl00_administrator_list_footer_row"><td>No administrators specified.</td></tr></table>'
        member='<script>var userLoggedIn = True;</script><input name="ctl00$ctl00$subgroup$subgroup_id" value="42"><div id="ctl00_ctl00_results_panel"><table><div id="ctl00_ctl00_member_repeater_empty_footer_div"><tr><td>No members found.</td></tr></div></table></div>'
        with patch.object(self.manager,'_read',side_effect=[response(admin),response('')]), patch.object(self.client.session,'post',return_value=response(member)):
            self.manager._assert_empty('42')

    def test_new_timezone_is_server_assigned(self):
        html=editor()+ '<select name="ctl00$address_panel$timezone_dropdown"><option value="-1" selected>Select</option></select>'
        with patch.object(self.manager,'inventory',side_effect=[BASE,EXISTING]), patch.object(self.manager,'_form',return_value=self.form(html)), patch.object(self.manager,'_submit'), patch.object(self.manager,'_verify',return_value={'id':'42'}) as verify:
            self.manager.add(parent='11',name='Example')
            self.assertNotIn(P+'address_panel$timezone_dropdown',verify.call_args.args[1])
        with patch.object(self.manager,'_form',return_value=self.form(html.replace('value="-1" selected','value="11" selected'))):
            with self.assertRaisesRegex(ChapterError,'timezone_dropdown'):
                self.manager._verify('42',form_fields(html))

    def test_cli_style_formats_and_absent_options(self):
        for action,args in [('add',['--parent','Texas','--name','Example']),('update',['42','--description','New']),('rm',['42'])]:
            method={'add':'add','update':'update','rm':'delete'}[action]
            with patch('club.cli.ChapterManager.'+method,return_value={'id':'42'}) as operation, patch('sys.stdout',io.StringIO()) as output:
                self.assertEqual(main(['chapter',action,*args,'--output','json']),0)
                self.assertEqual(json.loads(output.getvalue()),{'id':'42'})
                if action=='update':operation.assert_called_once_with('42',description='New')
                if action=='rm':operation.assert_called_once_with('42')

    def test_inventory_retains_closed_chapter_and_rejects_mismatch(self):
        def raw(i,level,children=[]):
            return {'value':f'/popup.aspx?page_id=382&club_id=454497&item_id={i}&action=action_here','attributes':{'node_id':i},'contextMenuID':level,'items':children}
        nodes=[raw('454497','level1Menu',[raw('11','level2Menu',[raw('42','level3Menu')])])]
        html='<div id="ctl00_ctl00_club_treeview"><span class="rtIn">AGA</span><span class="rtIn">Texas (11)</span><span class="rtIn">Example (42) (closed)</span></div><script>{"nodeData":'+json.dumps(nodes)+'}</script>'
        self.assertEqual(parse_inventory(html)['42']['parent_id'],'11')
        with self.assertRaises(ChapterError):parse_inventory(html.replace('item_id=42','item_id=99'))
