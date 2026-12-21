"""Post-deployment smoke check. Run with python3 -m tests.verify_render NAME.onrender.com."""
import getpass
import http.client
import re
import sys
from urllib.parse import urlencode


def verify(host):
    if not re.fullmatch(r'[a-z0-9-]+\.onrender\.com',host):
        raise ValueError('Use just your service hostname without https:// or a trailing slash')
    origin='https://'+host
    cookie=''
    def call(path, body=None):
        conn=http.client.HTTPSConnection(host,timeout=120)
        try:
            conn.request('GET' if body is None else 'POST',path,body, {
                'Cookie':cookie,'Origin':origin,'Content-Type':'application/x-www-form-urlencoded'})
            resp=conn.getresponse()
            return resp.status,resp.headers,resp.read(100000)
        finally:
            conn.close()
    code,headers,body=call('/')
    assert code==200 and b'Invitation password' in body and 'noindex' in headers['X-Robots-Tag']
    for path in ('/app.js','/resolve','/stream','/download','/image','/bundle','/metadata'):
        assert call(path,'' if path in ('/bundle','/resolve') else None)[0]==401
    assert call('/login','password=invalid')[0]==401
    print('PASS HTTPS, invitation gate and rejection checks')
    password=getpass.getpass('Temporary tester password for your own service (hidden): ')
    code,headers,_=call('/login',urlencode({'password':password}))
    assert code==303
    raw=headers['Set-Cookie']
    assert all(x in raw for x in ('__Host-mr','Secure','HttpOnly','SameSite=Strict'))
    cookie=raw.split(';')[0]
    try:
        assert b'data-friends' in call('/')[2]
        assert call('/app.js')[0]==200
        assert call('/stream?url=invalid')[0]==403
    finally:
        assert call('/logout','')[0]==303
    assert call('/app.js')[0]==401
    print('PASS session, media guard and logout. Test permitted public posts in a browser next.')


if __name__=='__main__':
    verify(sys.argv[1])
