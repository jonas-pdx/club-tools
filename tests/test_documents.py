import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from club.documents import (DocumentCache, DocumentError, Documents, parse_tree,
                            parse_rows, parse_document, parse_approvals)
from club.cli import parser


def tree():
    conf = {'_uniqueId':'ctl00$document_folder_treeview', 'nodeData':[
        {'value':'-1','items':[{'value':'10','items':[{'value':'11'}]}]}]}
    return '''<div class="RadTreeView"><ul><li><div><span class="rtIn">Root</span></div><ul>
    <li><div><span class="rtIn"><span class="fn">Hidden</span> (1 documents : 1 subfolders)</span></div>
    <ul><li><div><span class="rtIn"><span class="fn">Empty</span> (0 documents)</span></div></li></ul>
    </li></ul></li></ul></div><script>$create(Telerik.Web.UI.RadTreeView, '''+json.dumps(conf)+');</script>'


def summary():
    return dict(id='20', title='Example', folder_id='10', folder_path=['Hidden'], created_date='2020-01-02',
                visibility='Admin', rating=None, downloads=3, downloads_since='2020-01-03', format='Acrobat (PDF)',
                pending_approval=False, url='https://example.org/docs.ashx?id=20')


def table():
    return '''<form action="?page_id=82&item_id=10"><table class="manager-table"><thead><tr>
    <th>Title</th><th>Create<br>Date</th><th>Visibility</th><th colspan=2>Rating</th><th>#</th>
    <th>Downloads<br>Since</th><th>Format</th><th>Actions</th></tr></thead><tbody><tr>
    <td>Example</td><td>1/2/2020</td><td>Admin</td><td>N/A</td><td></td><td>3</td><td>1/3/2020</td>
    <td>Acrobat (PDF)</td><td><a class="view-link" href="/docs.ashx?id=20"></a></td>
    </tr></tbody></table></form>'''


def editor():
    values = {'title_text':'Example','authors_text':'Author', 'create_date_text':'1/2/2020',
              'revision_date_text':'','folder_picker_folder_id':'10'}
    html = '<form action="?page_id=83&item_id=20">'
    html += ''.join(f'<input id="ctl00_{k}" value="{v}">' for k,v in values.items())
    html += '''<textarea id="ctl00_description_text">Description</textarea>
    <select id="ctl00_visibility_dropdown"><option selected value="5">Administrators Only</option></select>
    <div><label>Filename</label><div class="plain-text"><div>example.pdf</div></div></div></form>'''
    conf = {'clientStateFieldID':'ctl00_tags_tag_box_ClientState',
            'entryData':[{'text':'Assigned','value':'1'}], 'dropDownItemData':[{'text':'Unassigned','value':'2'}]}
    return html+'<script>$create(Telerik.Web.UI.RadAutoCompleteBox, '+json.dumps(conf)+');</script>'


class DocumentsTest(unittest.TestCase):
    def test_tree_nested_and_empty(self):
        folders = parse_tree(tree())
        self.assertEqual([f['id'] for f in folders], ['10','11'])
        self.assertEqual(folders[1]['path'], ['Hidden','Empty'])
        self.assertEqual(folders[1]['count'], 0)
        with self.assertRaises(DocumentError): parse_tree(tree().replace('1 subfolders','2 subfolders'))

    def test_inventory_columns_counts_identity(self):
        folder = parse_tree(tree())[0]
        self.assertEqual(parse_rows(table(),folder,'https://example.org'), [summary()])
        for broken in [table().replace('id=20','id=bad'), table().replace('item_id=10','item_id=11'),
                       table().replace('<td>3</td>','<td>invalid</td>'), table()+'<div class="paging"><a>2</a></div>']:
            with self.assertRaises((DocumentError, ValueError)): parse_rows(broken,folder,'https://example.org')
        with self.assertRaises(DocumentError): parse_rows(table(),dict(folder,count=2),'https://example.org')

    def test_editor_tags_filename_identity(self):
        result = parse_document(editor(),summary())
        self.assertEqual(result['tags'], [{'id':'1','name':'Assigned'}])
        self.assertIsNone(result['revision_date'])
        for broken in [editor().replace('example.pdf','../example.pdf'), editor().replace('item_id=20','item_id=21')]:
            with self.assertRaises(DocumentError): parse_document(broken, summary())

    def test_approval_queue(self):
        self.assertEqual(parse_approvals('<table class="manager-table"><tbody></tbody><tr><td>There are no documents awaiting approval.</td></tr></table>'), [])
        html = '<table class="manager-table"><tbody><tr><td></td><td>Pending</td><td>1/2/2020</td><td>User</td><td>PDF</td><td><a class="view-link" href="/docs.ashx?id=21"></a></td></tr></tbody></table>'
        self.assertEqual(parse_approvals(html)[0]['id'],'21')
        with self.assertRaises(DocumentError): parse_approvals(html.replace('<td>User</td>',''))

    def test_cache_failure_and_corrupt_binary(self):
        with TemporaryDirectory() as tmp:
            cache = DocumentCache('https://example.org',tmp)
            content=b'%PDF-example'; blob='file-20-test'; Path(tmp,blob).write_bytes(content)
            record=dict(parse_document(editor(),summary()),blob=blob,sha256=hashlib.sha256(content).hexdigest())
            fetch=Mock(return_value=record)
            first=cache.read('file','20',fetch,0)
            self.assertEqual(cache.read('file','20',Mock(side_effect=AssertionError),None),first)
            failing=Mock(side_effect=DocumentError('failed'))
            with self.assertRaises(DocumentError): cache.read('file','20',failing,0)
            self.assertEqual(cache.read('file','20',fetch,None),first)
            Path(tmp,blob).write_bytes(b'corrupt')
            with self.assertRaises(DocumentError): cache.read('file','20',failing,None)
            self.assertEqual(cache.path_for('file','20').stat().st_mode & 0o777, 0o600)

    def test_inventory_cache_rejects_duplicates(self):
        with TemporaryDirectory() as tmp:
            cache=DocumentCache('https://example.org',tmp)
            inv={'total':2,'documents':[summary(),summary()], 'folders':[]}
            with self.assertRaises(ValueError): cache.read('inventory',None,lambda:inv,0)

    def test_download_redirect_and_html(self):
        client=Mock(); client.options=SimpleNamespace(host='https://example.org')
        client.authenticated.side_effect=lambda f, accepted:f()
        def response(content=b'%PDF-example',mime='application/pdf'):
            return SimpleNamespace(status_code=200,is_redirect=False,content=content,headers={'Content-Type':mime},raise_for_status=lambda:None)
        client.session.get.side_effect=[SimpleNamespace(status_code=302,is_redirect=True,headers={'Location':'https://s3.amazonaws.com/bucket/file'}),response()]
        docs=Documents(client)
        self.assertEqual(docs._download('20')[0],b'%PDF-example')
        client.session.get.side_effect=[response(b'<html>error</html>','text/html')]
        with self.assertRaises(DocumentError): docs._download('20')
        client.session.get.side_effect=[SimpleNamespace(status_code=302,is_redirect=True,headers={'Location':'http://evil.test/file'})]
        with self.assertRaises(DocumentError): docs._download('20')

    def test_get_cache_hit_copy_and_metadata_only(self):
        with TemporaryDirectory() as tmp:
            client=Mock(); client.options=SimpleNamespace(host='https://example.org')
            docs=Documents(client,cache=DocumentCache('https://example.org',Path(tmp)/'cache'))
            docs.list=Mock(return_value={'documents':[summary()], 'folders':[{'id':'10'}],
                                         'last_refreshed':'2026-10-02 00:00_00 +0000'})
            docs._get=Mock(return_value=editor())
            docs._download=Mock(return_value=(b'%PDF-example','application/pdf'))
            first=docs.get('20')
            self.assertEqual(Path(first['local_path']).read_bytes(),b'%PDF-example')
            docs.list.side_effect=AssertionError('cache should not fetch inventory')
            docs._get.side_effect=AssertionError('cache should not fetch metadata')
            docs._download.side_effect=AssertionError('cache should not download')
            copied=docs.get('20',out=Path(tmp)/'copy.pdf')
            self.assertEqual(Path(copied['local_path']).read_bytes(),b'%PDF-example')
            self.assertEqual(first['sha256'],copied['sha256'])
            docs.list.side_effect=None; docs._get.side_effect=None
            meta=docs.get('20',metadata_only=True)
            self.assertNotIn('blob',meta)
            self.assertNotIn('local_path',meta)
            with self.assertRaises(ValueError): docs.get('20',out='-')

    def test_missing_dates(self):
        rows=parse_rows(table().replace('1/2/2020','N/A'),parse_tree(tree())[0],'https://example.org')
        self.assertIsNone(rows[0]['created_date'])

    def test_cli(self):
        args=parser().parse_args(['doc','get','20','--metadata-only','--max-age','none','--output','json'])
        self.assertTrue(args.metadata_only)
        self.assertIsNone(args.max_age_secs)
        with self.assertRaises(SystemExit): parser().parse_args(['doc','get','20','--metadata-only','--out','file'])


if __name__=='__main__': unittest.main()
