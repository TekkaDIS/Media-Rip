import hashlib
import http.client
import json
import secrets
import threading
import unittest
import zipfile
import io
from unittest.mock import patch
from urllib.parse import urlencode

import core
import friends
import server
from tests.test_http import upstream, POST, VIDEO, PNG, ITEMS

HOST = 'test-only.onrender.com'
ORIGIN = 'https://' + HOST


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.password = secrets.token_urlsafe(32)
        self.gate = friends.FriendsGate(ORIGIN,hashlib.sha256(self.password.encode()).hexdigest())
        self.srv = server.Server(('127.0.0.1',0),friends.Render)
        self.srv.gate = self.gate
        threading.Thread(target=self.srv.serve_forever,args=(.02,),daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.remote = self.enterContext(patch('core.open_url',side_effect=upstream))
        self.cookie = ''

    def call(self,path,body=None,**headers):
        conn = http.client.HTTPConnection(*self.srv.server_address,timeout=4)
        try:
            conn.request('GET' if body is None else 'POST',path,body,
                         {'Host':HOST,'Origin':ORIGIN,'X-Forwarded-Proto':'https','Cookie':self.cookie,
                          'Content-Type':'application/x-www-form-urlencoded',**headers})
            r = conn.getresponse()
            return r.status,r.headers,r.read()
        finally:
            conn.close()

    def login(self):
        code,headers,_ = self.call('/login',urlencode({'password':self.password}))
        self.assertEqual(code,303)
        self.cookie = headers['Set-Cookie'].split(';')[0]

    def lookup(self):
        code,_,data = self.call('/resolve',urlencode({'url':'https://mobile.twitter.com/i/status/'+POST+'?s=1'}))
        self.assertEqual(code,200)
        return json.loads(data)

    def test_proxy(self):
        self.assertEqual(self.call('/',**{'X-Forwarded-Proto':'http'})[0],400)
        self.assertEqual(self.call('/',Host='different.onrender.com')[0],400)
        self.assertIn(b'Invitation password',self.call('/')[2])
        for path in ('/resolve','/metadata','/download','/image','/stream','/bundle','/app.js','/friends.py'):
            self.assertEqual(self.call(path,'' if path in ('/resolve','/bundle') else None)[0],401)
        self.login()
        self.assertIn(b'data-friends',self.call('/')[2])
        self.assertEqual(self.call('/resolve','',Origin='null')[0],403)
        self.assertEqual(self.call('/logout','')[0],303)
        self.assertEqual(self.call('/app.js')[0],401)
        self.remote.assert_not_called()

    def test_denied(self):
        self.login()
        for u in ('https://x.com/i/status/no','https://t.co/sample',ITEMS[0]['url'],
                  'https://x.com.invalid/i/status/111','https://127.0.0.1/i/status/111'):
            self.assertEqual(self.call('/resolve',urlencode({'url':u}))[0],400)
        for path in ('/stream','/download','/metadata','/image'):
            self.assertEqual(self.call(path+'?'+urlencode(ITEMS[0]))[0],403)
        self.assertEqual(self.call('/bundle',urlencode({'items':json.dumps(ITEMS)}))[0],403)
        self.remote.assert_not_called()

    def test_creator_denial(self):
        self.login()
        with patch('x_adapter.provider_json',return_value={'tweet':{'download_allowed':False}}):
            self.assertEqual(self.call('/resolve','url=https://x.com/i/status/'+POST)[0],403)
        self.assertFalse(self.gate.grants)

    def test_selection(self):
        self.login()
        image,video = self.lookup()
        ref = video['variants'][0]['ref']
        code,h,data = self.call('/stream?url='+ref,Range='bytes=3-50')
        self.assertEqual((code,data),(206,VIDEO[3:51]))
        self.assertEqual(self.gate.used,48)
        self.assertEqual(self.call('/image?url='+image['variants'][0]['ref'])[2],PNG)
        items = [{'url':row['variants'][-1]['ref']} for row in (image,video)]
        code,h,data = self.call('/bundle',urlencode({'items':json.dumps(items)}))
        self.assertEqual(code,200)
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            self.assertEqual([z.read(n) for n in z.namelist()],[PNG,VIDEO[:90000]])
        self.assertEqual(self.gate.used,48+len(PNG)+len(data))
        self.gate.limit = self.gate.used
        self.assertEqual(self.call('/download?url='+ref)[0],429)
        self.login()
        self.assertEqual(self.call('/stream?url='+ref)[0],403)

    def test_minute_budget_before_headers(self):
        self.login()
        image,video = self.lookup()
        photo = image['variants'][0]['ref']
        ref = video['variants'][0]['ref']
        budget = core.ByteBudget(len(PNG)+10)
        with patch('core.bandwidth',budget):
            self.assertEqual(self.call('/image?url='+photo)[2], PNG)
            for route,body in [('/download?url='+ref,None),
                               ('/bundle',urlencode({'items':json.dumps([{'url':photo},{'url':ref}])}))]:
                code,headers,data = self.call(route,body)
                self.assertEqual(code,429)
                self.assertNotIn('Content-Disposition',headers)
                self.assertEqual(json.loads(data)['error']['code'],'rate_limit')
            self.assertEqual(budget.total,len(PNG))
            self.assertEqual(self.gate.used,len(PNG))
            self.assertEqual(self.call('/stream?url='+ref,Range='bytes=0-9')[2],VIDEO[:10])
            self.assertEqual(budget.total,len(PNG)+10)

    def test_dynamic_posts(self):
        self.login()
        photo = ITEMS[0]['url']
        with patch('x_adapter.provider_json') as lookup:
            for post, count in [('111',1),('222',2),('333',4)]:
                photos = [{'type':'photo','url':photo}
                          for i in range(count)]
                lookup.return_value = {'tweet':{'id':post,'media':{'all':photos}}}
                link = f'https://mobile.twitter.com/news/status/{post}/photo/1?s=19&extra=ignored'
                code,_,raw = self.call('/resolve',urlencode({'url':link}))
                self.assertEqual(code,200)
                lookup.assert_called_with('https://api.fxtwitter.com/i/status/'+post)
                rows = json.loads(raw)
                self.assertEqual(len(rows),count)
                for i,row in enumerate(rows,1):
                    self.assertEqual((row['postId'],row['index']),(post,i))
                    ref = row['variants'][0]['ref']
                    code,h,body = self.call('/download?url='+ref)
                    self.assertEqual((code,body),(200,PNG))
                    self.assertIn(post,h['Content-Disposition'])
        self.assertNotIn(b'approved',self.call('/')[2])

    def test_dynamic_denials(self):
        self.login()
        photo = {'type':'photo','url':ITEMS[0]['url']}
        for record,status in [({'code':404},404),({'tweet':{'deleted':True}},404),
                              ({'tweet':{'id':'999'}},502),({'tweet':{'id':'111'}},422),
                              ({'tweet':{'author':{'protected':True}}},403),
                              ({'tweet':{'visibility':'private'}},403),
                              ({'tweet':{'media':{'all':[dict(photo,allow_download_status='denied')]}}},403)]:
            with patch('x_adapter.provider_json',return_value=record):
                self.assertEqual(self.call('/resolve','url=https://x.com/i/status/111')[0],status)
                self.assertFalse(self.gate.grants)

    def test_session_rate_before_provider(self):
        self.login()
        self.gate.rate = core.Window(1)
        self.lookup()
        self.remote.reset_mock()
        self.assertEqual(self.call('/resolve','url=https://x.com/i/status/111')[0],429)
        self.remote.assert_not_called()
