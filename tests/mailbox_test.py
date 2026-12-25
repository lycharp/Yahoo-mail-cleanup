"""Moves, deletes and undoes mail in a local Dovecot mailbox. Start it with tests/run_mailbox_test.sh (Linux, root)."""
import sys,os,time,imaplib,ssl
sys.path.insert(0,os.path.join(os.path.dirname(__file__),'..','app'))
import yahoo_cleanup as y
U,P='paul@yahoo.com','abcdefghijklmnop'
def raw(): 
    c=imaplib.IMAP4_SSL('localhost',9994,ssl_context=ssl.create_default_context()); c.login(U,P); return c
c=raw()
def add(folder,frm,subj,n,date='01-Dec-2026 10:00:00 +0000',flags='',size=100):
    for i in range(n):
        c.append(folder,flags,'"%s"'%date,f'From: {frm}\r\nTo: {U}\r\nSubject: {subj} {i}\r\nMessage-ID: <{frm.encode().hex()[:20]}{subj[:3].encode().hex()}{i}@x>\r\n\r\n{"x"*size}\r\n'.encode())
add('INBOX','"Best Deals" <deals@shop.example>','Sale',620,size=3000)
add('INBOX','"Best Deals" <deals@shop.example>','Old',30,date='05-Jan-2020 10:00:00 +0000')
add('INBOX','=?utf-8?q?Caf=C3=A9_News?= <news@cafe.example>','=?utf-8?q?Caf=C3=A9?=',40,flags='\\Seen')
add('INBOX','Big <big@bulk.example>','Big',1500,date='03-Mar-2025 10:00:00 +0000')
add('INBOX','Chase <alerts@chase.com>','Statement',12)
add('INBOX','SSA <no-reply@ssa.gov>','Benefits',8)
add('INBOX','undisclosed','weird',2); add('INBOX',f'Me <{U}>','self',3)
add('Trash','"Best Deals" <deals@shop.example>','Prior',5)
c.append('INBOX','',None,b'Subject: no from\r\n\r\nx\r\n')
c.select('INBOX'); c.store('1','+FLAGS','(\\Deleted)')   # a stray flagged email must never be erased
def count(f):
    k=raw(); return int(k.select('"%s"'%f)[1][0])
def job():
    while y.app.job['state']=='running': time.sleep(.05)
    assert y.app.job['state']=='done',y.app.job; return y.app.job['result']
def bad(fn,text):
    try: fn()
    except y.UserError as e: assert text in str(e),e; return
    raise AssertionError('no error: '+text)
bad(lambda:y.api_login({'user':U,'password':'wrong'}),'did not accept')
r=y.api_login({'user':U,'password':'abcd efgh ijkl mnop'}); print(r['folders'],y.app.box.caps>= {'MOVE','UIDPLUS'})
def scan(**k): y.api_scan({'folder':'INBOX',**k}); job(); return {r['email']:r for r in y.app.scan_view()['rows']}
assert y.is_protected('x@txdmv.gov') and not y.is_protected('x@notgov')
def run_suite(tag):
    total=count('INBOX'); t0=count('Trash')
    s=scan(); assert s['deals@shop.example']['count']==650,s; assert s['news@cafe.example']['name']=='Café News' and s['news@cafe.example']['unread']==0
    assert s['alerts@chase.com']['financial'] and s['no-reply@ssa.gov']['protected'] and s['(no sender)']['protected'] and y.app.scan['own']==3
    assert not y.app.scan['short'] and s['big@bulk.example']['count']==1500 and y.app.scan['in_folder']==total
    assert scan(before='2025-03-03').keys()=={'deals@shop.example'} and scan(before='2025-03-04')['big@bulk.example']['count']==1500
    assert scan(before='2021-01-01')['deals@shop.example']['count']==30
    assert sum(r['count'] for r in scan(limit=20).values())<=20
    scan()
    for who in ('no-reply@ssa.gov','(no sender)'):
        y.api_move({'items':[{'email':who}],'delete':True}); 
        while y.app.job['state']=='running': time.sleep(.05)
        assert 'protected' in y.app.job['error']
    y.api_move({'items':[{'email':'deals@shop.example','folder':'Trash'}]})
    while y.app.job['state']=='running': time.sleep(.05)
    assert "own folders" in y.app.job['error']; assert count('INBOX')==total
    # delete + undo
    y.api_move({'items':[{'email':'deals@shop.example'}],'delete':True}); r=job(); assert r['moved']==650,r
    assert count('INBOX')==total-650 and count('Trash')==t0+650
    assert 'deals@shop.example' not in {r['email'] for r in y.app.scan_view()['rows']}
    y.app.start('undo',y.app.do_undo); r=job(); assert r=={'back':650,'missing':0},r
    assert count('INBOX')==total and count('Trash')==t0
    # folders incl non-ascii, two senders to one
    scan(); y.api_move({'items':[{'email':'news@cafe.example','folder':'Café & Co'},{'email':'alerts@chase.com','folder':'café & co'}]}); assert job()['moved']==52
    assert 'Café & Co' in y.api_folders({}),y.api_folders({}); assert count('INBOX')==total-52
    # reconnect after a dropped idle connection
    y.app.box.conn.sock.shutdown(2)
    y.app.start('undo',y.app.do_undo); r=job(); assert r=={'back':52,'missing':0},r; assert count('INBOX')==total
    print('ok',tag)
run_suite('MOVE+COPYUID')
# server that moves but does not report new ids
orig=y.Mailbox.move; y.Mailbox.move=lambda s,u,d:(orig(s,u,d),None)[1]; run_suite('no COPYUID'); y.Mailbox.move=orig
# no MOVE: copy, flag, expunge by id
oc=y.Mailbox.connect
def nomove(s): oc(s); s.caps.discard('MOVE')
y.Mailbox.connect=nomove; y.app.box.caps.discard('MOVE'); run_suite('COPY fallback')
y.app.box.caps.discard('UIDPLUS'); n=count('INBOX'); scan(); y.api_move({'items':[{'email':'deals@shop.example'}],'delete':True})
while y.app.job['state']=='running': time.sleep(.05)
assert 'no safe way' in y.app.job['error'] and count('INBOX')==n; y.app.box.caps.add('UIDPLUS')
y.Mailbox.connect=oc; y.app.box.connect()
# server that quietly cuts long answers off at 100 emails, keeping the newest or the oldest
s0=y.Mailbox.ok
for part in (slice(-100,None),slice(0,100)):
    def cut(self,res,doing):
        d=s0(self,res,doing); return d[part] if doing=='listing emails' else d
    y.Mailbox.ok=cut; r=scan(); y.Mailbox.ok=s0
    assert r['deals@shop.example']['count']==650 and r['big@bulk.example']['count']==1500 and not y.app.scan['short']
# server that hides mail outright: the page must say so
def hide(self,res,doing):
    d=s0(self,res,doing); return [x for x in d if not re.search(rb'UID \d*7 ',x)] if doing=='listing emails' else d
import re
y.Mailbox.ok=hide; scan(); y.Mailbox.ok=s0; assert y.app.scan['short']>100
# connection dropped mid-scan
oh=y.Mailbox.headers; k=[0]
def drop(self,*a):
    k[0]+=1
    if k[0]==2: self.conn.sock.shutdown(2)
    return oh(self,*a)
y.Mailbox.headers=drop; assert scan()['deals@shop.example']['count']==650; y.Mailbox.headers=oh
# mail gone from inbox elsewhere since the scan
scan(); d=raw(); d.select('INBOX'); u=d.uid('SEARCH','FROM','cafe')[1][0].split()[:10]; d.uid('MOVE',b','.join(u).decode(),'Bulk')
y.api_move({'items':[{'email':'news@cafe.example'}],'delete':True}); r=job(); assert (r['moved'],r['skipped'])==(30,10),r
assert y.utf7_decode(y.utf7_encode('Ünï & 日本/x'))=='Ünï & 日本/x'
# stray \Deleted email survived all of it
d.select('INBOX'); assert d.search(None,'DELETED')[1][0].split(); print('ALL OK')
