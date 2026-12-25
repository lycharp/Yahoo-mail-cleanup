"""Run on a Mac against the unzipped download: /usr/bin/python3 tests/mac_check.py <folder>"""
import json, os, re, subprocess, sys, tempfile, urllib.request
from pathlib import Path
folder = Path(sys.argv[1]).resolve()
os.environ.update(YAHOO_CLEANUP_DATA=tempfile.mkdtemp(), YAHOO_CLEANUP_NO_BROWSER='1', PYTHONUNBUFFERED='1')
os.environ['SSL_CERT_FILE'] = '/nowhere'          # like a fresh Python from python.org, which has no certificates
sys.path.insert(0, str(folder / 'app'))
import imaplib, yahoo_cleanup as y
print('Python', sys.version)
who, secret = 'someone@yahoo.com', 'abcd"ef\\gh$ijkl'
y.remember_login(who, 'older'); y.remember_login(who, secret)
assert y.saved_login() == (who, secret)
assert 'abcd' not in (y.DATA / 'login.json').read_text()
y.forget_login(); assert y.saved_login() is None
try:
    y.keychain('find-generic-password', a=who, w=''); raise SystemExit('still in the keychain')
except OSError:
    print('keychain ok')
for host, port in y.SERVERS:
    c = imaplib.IMAP4_SSL(host, port, ssl_context=y.secure(), timeout=30); print('reached', host); c.logout()
starter = folder / 'Start Yahoo Cleanup (Mac).command'
assert os.access(starter, os.X_OK), 'starter is not runnable after unzipping'
p = subprocess.Popen([str(starter)], cwd='/', stdout=subprocess.PIPE, stdin=subprocess.DEVNULL, text=True)
url = next(m.group(0) for m in (re.search(r'http://127\S+', line) for line in p.stdout) if m)
assert 'Sign in to Yahoo Mail' in urllib.request.urlopen(url).read().decode()
base, token = url.split('/?')
def post(name):
    return json.load(urllib.request.urlopen(urllib.request.Request(f'{base}/api/{name}', b'{}', {'X-Token': token})))
state = post('state')['ok']; assert state['canRemember'] and state['mac'], state
post('quit'); assert p.wait(15) == 0
print('starter, page and quit ok')
