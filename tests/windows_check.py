"""Run on Windows against the unzipped download: python tests/windows_check.py <folder>"""
import json, os, re, subprocess, sys, tempfile, urllib.request
from pathlib import Path
folder = Path(sys.argv[1]).resolve()
data = tempfile.mkdtemp()
env = {**os.environ, 'YAHOO_CLEANUP_DATA': data, 'YAHOO_CLEANUP_NO_BROWSER': '1', 'PYTHONUNBUFFERED': '1'}
# 1. the pieces, using the bundled Python
code = f'''
import sys; sys.path.insert(0, {str(folder / "app")!r})
import imaplib, ssl, yahoo_cleanup as y
assert "YahooMailCleanup" in sys.executable, sys.executable
y.remember_login("someone@yahoo.com", "abcdefghijklmnop")
assert y.saved_login() == ("someone@yahoo.com", "abcdefghijklmnop")
assert "abcdefghijklmnop" not in (y.DATA / "login.json").read_text()
big = bytes(range(256)) * 40000
assert y.dpapi(y.dpapi(big, True), False) == big
print("password and scan encryption ok")
for host, port in y.SERVERS:
    c = imaplib.IMAP4_SSL(host, port, ssl_context=ssl.create_default_context(), timeout=30)
    print("reached", host, c.capabilities); c.logout()
'''
subprocess.run([folder / 'python/python.exe', '-c', code], env=env, check=True)
# 2. the double-click starter
p = subprocess.Popen(['cmd', '/c', str(folder / 'Start Yahoo Cleanup.bat')], env=env, cwd=tempfile.gettempdir(),
                     stdout=subprocess.PIPE, stdin=subprocess.DEVNULL, text=True)
url = next(m.group(0) for line in p.stdout if (m := re.search(r'http://127\S+', line)))
page = urllib.request.urlopen(url).read().decode()
assert 'Sign in to Yahoo Mail' in page
base, token = url.split('/?')
def post(name):
    r = urllib.request.Request(f'{base}/api/{name}', b'{}', {'X-Token': token})
    return json.load(urllib.request.urlopen(r))
state = post('state')['ok']
assert state['canRemember'] and state['savedUser'] == 'someone@yahoo.com', state
post('quit')
assert p.wait(15) == 0
print('starter, page and quit ok')
