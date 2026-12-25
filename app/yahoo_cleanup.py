"""Yahoo Mail Cleanup 1.5

Runs only on this computer. Shows which senders fill a Yahoo folder, then moves the
senders you pick into folders, or to Yahoo's Trash (which Yahoo empties after 7 days).

Safety rules kept by this program:
  - Scanning opens the folder read-only.
  - Only emails counted by the scan are ever moved. They are named by Yahoo's permanent
    id numbers, and nothing moves if Yahoo has renumbered the folder since the scan.
  - "Delete" means "move to Trash". Nothing is erased by this program.
  - Protected senders are refused here, not just hidden on the page.
"""
import base64, ctypes, email.header, email.utils, gzip, hmac, html, imaplib, json, os, re
import secrets, ssl, subprocess, sys, threading, time, webbrowser
from collections import Counter
from datetime import date, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

VERSION = '1.5'

# The first is the server Yahoo gives for reading a whole mailbox; the everyday one
# shows only the newest 10,000 emails in a folder, so it is just the fallback.
SERVERS = [('export.imap.mail.yahoo.com', 993), ('imap.mail.yahoo.com', 993)]
if os.environ.get('YAHOO_CLEANUP_SERVER'):          # for testing against another mail server
    _h, _p = os.environ['YAHOO_CLEANUP_SERVER'].rsplit(':', 1)
    SERVERS = [(_h, int(_p))]

HERE = Path(__file__).resolve().parent
WINDOWS, MAC = sys.platform == 'win32', sys.platform == 'darwin'


def protected_domains():
    """Mail from these domains (and their subdomains) can never be selected or moved.
    Add your own to protected.txt beside this file, one per line."""
    own = []
    try:
        own = (HERE / 'protected.txt').read_text('utf-8-sig').lower().split('\n')
    except FileNotFoundError:
        pass
    own = [d.strip().lstrip('@') for d in own if d.strip() and not d.strip().startswith('#')]
    return ['gov', *own]


PROTECTED_DOMAINS = protected_domains()

# These can be moved, but are tagged "Financial" and never picked by "Select suggested".
FINANCIAL = re.compile(
    r'(bank|credit|invest|broker|mortgage|insurance|401k|(^|\.)tax|wellsfargo|chase\.com|citi(bank)?\.|'
    r'discover\.com|americanexpress|aexp|capitalone|fidelity|schwab|vanguard|ameriprise|etrade|'
    r'merrill|morganstanley|tiaa|usaa|paypal|venmo|zellenow|coinbase|robinhood|quicken|intuit|'
    r'turbotax|hrblock|equifax|experian|transunion)', re.I)

EMAIL_NAMES = {
    'calendar-notification@google.com': 'Google Calendar', 'photos@onedrive.com': 'OneDrive',
    'noreply@redditmail.com': 'Reddit', 'alerts@notify.wellsfargo.com': 'Wells Fargo',
    'recommendations@mail.zillow.com': 'Zillow', 'no-reply@mail.yelp.com': 'Yelp',
    'no.reply.alerts@chase.com': 'Chase Alerts', 'microsoft365@updates.microsoft.com': 'Microsoft 365',
    'msa@communication.microsoft.com': 'Microsoft Account',
    'southwestairlines@iluv.southwest.com': 'Southwest Airlines',
    'noreply@github.com': 'GitHub', 'uber@uber.com': 'Uber'}
DOMAIN_NAMES = {
    'reddit.com': 'Reddit', 'redditmail.com': 'Reddit', 'onedrive.com': 'OneDrive', 'zillow.com': 'Zillow',
    'yelp.com': 'Yelp', 'wellsfargo.com': 'Wells Fargo', 'chase.com': 'Chase', 'microsoft.com': 'Microsoft',
    'google.com': 'Google', 'github.com': 'GitHub', 'uber.com': 'Uber', 'hotels.com': 'Hotels.com',
    'expedia.com': 'Expedia', 'southwest.com': 'Southwest Airlines', 'cvs.com': 'CVS',
    'coinbase.com': 'Coinbase', 'discover.com': 'Discover', 'fidelity.com': 'Fidelity',
    'ameriprise.com': 'Ameriprise', 'quicken.com': 'Quicken', 'linkedin.com': 'LinkedIn',
    'amazon.com': 'Amazon', 'paypal.com': 'PayPal', 'facebookmail.com': 'Facebook',
    'nextdoor.com': 'Nextdoor', 'patreon.com': 'Patreon', 'coingecko.com': 'CoinGecko'}
SHARED_DOMAINS = {
    'ccsend.com', 'constantcontact.com', 'mailchimp.com', 'mcsv.net', 'sendgrid.net', 'amazonses.com',
    'mailgun.org', 'substack.com', 'gmail.com', 'yahoo.com', 'outlook.com', 'hotmail.com', 'icloud.com', 'aol.com'}
RESERVED = {'inbox', 'sent', 'spam', 'bulk', 'bulk mail', 'trash', 'draft', 'drafts', 'archive', 'outbox'}
GENERIC = re.compile(
    r'^(no[-_.]?reply|do[-_.]?not[-_.]?reply|notifications?|notify|alerts?|info|news|newsletter|updates?|support|'
    r'hello|hi|team|mail|email|messages?|contact|services?|customerservice|admin|welcome|offers|deals|marketing|'
    r'communications?|accounts?|billing|orders?)$', re.I)
AUTOMATED = re.compile(
    r'(no[-_.]?reply|donotreply|do[-_.]not|notification|notify|alert|newsletter|news|digest|update|mailer|marketing|'
    r'promo|deals|offers|recommendation|welcome|statement|receipt|billing|photos|info|support|team|hello)', re.I)

BATCH_READ = 500
BATCH_MOVE = 200
PAUSE = 0.15                       # seconds between requests, to stay polite to Yahoo
SCAN_KEPT = 12 * 3600              # how long the last scan can be reused
DATA = Path(os.environ.get('YAHOO_CLEANUP_DATA') or
            Path(os.environ.get('LOCALAPPDATA') or
                 (Path.home() / 'Library/Application Support' if MAC else Path.home())) / 'YahooMailCleanup')

imaplib._MAXLINE = 50_000_000       # a big folder's list of ids arrives as one very long line


class UserError(Exception):
    """A problem worded for the person using the page."""


class TooMany(UserError):
    """Yahoo asked us to slow down."""
    def __init__(self, said):
        super().__init__(f'Yahoo says there have been too many requests. Wait an hour or so, then try again. Yahoo said: {said}')


TOO_MANY = re.compile(r'\[LIMIT\]|too many|rate.?limit|over ?quota|throttl', re.I)


# ------------------------------ small file store ------------------------------

def load_json(name, default):
    try:
        return json.loads((DATA / name).read_text('utf-8'))
    except (OSError, ValueError):
        return default


def save_json(name, value):
    DATA.mkdir(parents=True, exist_ok=True)
    tmp = DATA / (name + '.tmp')
    tmp.write_text(json.dumps(value), 'utf-8')
    os.replace(tmp, DATA / name)


def dpapi(data, protect):
    """Windows' own per-user encryption: only this Windows account can read it back."""
    class Blob(ctypes.Structure):
        _fields_ = [('n', ctypes.c_uint32), ('p', ctypes.POINTER(ctypes.c_char))]
    crypt, kernel = ctypes.WinDLL('crypt32'), ctypes.WinDLL('kernel32')
    fn = crypt.CryptProtectData if protect else crypt.CryptUnprotectData
    fn.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                   ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(Blob)]
    fn.restype = ctypes.c_int
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    buf = ctypes.create_string_buffer(data, len(data))
    src, out = Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), Blob()
    if not fn(ctypes.byref(src), None, None, None, None, 1, ctypes.byref(out)):
        raise OSError('Windows could not encrypt or decrypt the password.')
    try:
        return ctypes.string_at(out.p, out.n)
    finally:
        kernel.LocalFree(ctypes.cast(out.p, ctypes.c_void_p))


def keychain(command, **options):
    """Runs one command of the Mac's own keychain tool. It is typed in, so the password never shows in a process list."""
    words = [command] + [x for k, v in {**options, 's': 'YahooMailCleanup'}.items()
                         for x in ('-' + k, '"' + v.replace('\\', '\\\\').replace('"', '\\"') + '"' if v else '') if x]
    done = subprocess.run(['/usr/bin/security', '-i'], input=' '.join(words) + '\n', capture_output=True, text=True, timeout=60)
    if done.returncode or done.stderr.strip():
        raise OSError('The Mac keychain refused.')
    return done.stdout.rstrip('\n')


CAN_REMEMBER = WINDOWS or MAC


def remember_login(user, password):
    if MAC:
        keychain('add-generic-password', U='', a=user, w=password)
        save_json('login.json', {'user': user})
    else:
        save_json('login.json', {'user': user, 'secret': base64.b64encode(dpapi(password.encode(), True)).decode()})


def saved_login():
    rec = load_json('login.json', None)
    if not rec or not CAN_REMEMBER:
        return None
    try:
        if MAC:
            return rec['user'], keychain('find-generic-password', a=rec['user'], w='')
        return rec['user'], dpapi(base64.b64decode(rec['secret']), False).decode()
    except Exception:
        return None


def forget_login():
    rec = load_json('login.json', None)
    if rec and MAC:
        try:
            keychain('delete-generic-password', a=rec['user'])
        except OSError:
            pass                                         # already gone
    (DATA / 'login.json').unlink(missing_ok=True)


# ------------------------------ names and rules ------------------------------

def decode_header(raw):
    try:
        out = ''.join(p.decode(c or 'utf-8', 'replace') if isinstance(p, bytes) else p
                      for p, c in email.header.decode_header(raw))
    except (LookupError, ValueError, email.errors.HeaderParseError):
        out = raw
    return re.sub(r'\s+', ' ', out).strip()


def parse_from(raw):
    name, addr = email.utils.parseaddr(raw)
    if '@' not in addr:
        m = re.search(r'[^\s<>"\'(),;:]+@[^\s<>"\'(),;:]+', raw)
        addr = m.group(0) if m else ''
    return addr.strip().lower(), decode_header(name)


def main_domain(domain):
    parts = domain.lower().split('.')
    if len(parts) > 2 and len(parts[-1]) == 2 and parts[-2] in ('co', 'com', 'org', 'net', 'gov', 'edu', 'ac'):
        return '.'.join(parts[-3:])
    return '.'.join(parts[-2:])


def friendly_name(addr, names):
    if addr in EMAIL_NAMES:
        return EMAIL_NAMES[addr]
    for raw, _ in names.most_common():
        n = re.sub(r'\s+via\s+.+$', '', raw.strip('"\' '), flags=re.I)
        if n and '@' not in n and not GENERIC.match(n.replace(' ', '')) and re.search(r'\w', n):
            return clean_folder(n[:45]) or addr
    local, _, domain = addr.partition('@')
    reg = main_domain(domain)
    if reg in DOMAIN_NAMES:
        return DOMAIN_NAMES[reg]
    base = local if reg in SHARED_DOMAINS or not domain else reg.split('.')[0]
    return re.sub(r'[._+\-]+', ' ', base).strip().title() or addr


def clean_folder(name):
    n = re.sub(r'[\x00-\x1f\x7f"\\*%]', '', str(name or '')).replace('/', '-')
    return re.sub(r'\s+', ' ', n).strip()[:80]


def folder_path(nest, name):
    """('2023/Bills', 'Schwab') -> ['2023', 'Bills', 'Schwab']"""
    name = clean_folder(name)
    if not name:
        raise UserError('A folder name is empty.')
    path = [p for p in map(clean_folder, str(nest or '').split('/')) if p] + [name]
    if path[0].lower() in RESERVED and not (len(path) > 1 and path[0].lower() == 'archive'):
        raise UserError(f'"{path[0]}" is one of Yahoo\'s own folders. Pick another name.')
    return path


def in_protected_domain(addr):
    domain = addr.rpartition('@')[2]
    return any(domain == d or domain.endswith('.' + d) for d in PROTECTED_DOMAINS)


def is_protected(addr):
    return addr in settings['protected'] or in_protected_domain(addr)


settings = {'protected': [], **load_json('settings.json', {})}


# ------------------------------ IMAP helpers ------------------------------

def utf7_encode(s):
    out, run = [], []

    def flush():
        if run:
            b = base64.b64encode(''.join(run).encode('utf-16-be')).decode().rstrip('=').replace('/', ',')
            out.append('&' + b + '-')
            run.clear()
    for ch in s:
        if ' ' <= ch <= '~':
            flush()
            out.append('&-' if ch == '&' else ch)
        else:
            run.append(ch)
    flush()
    return ''.join(out)


def utf7_decode(s):
    def one(m):
        if not m.group(1):
            return '&'
        b = m.group(1).replace(',', '/')
        return base64.b64decode(b + '=' * (-len(b) % 4)).decode('utf-16-be', 'replace')
    try:
        return re.sub(r'&([^-]*)-', one, s)
    except ValueError:
        return s


def quoted(folder):
    return '"' + utf7_encode(folder).replace('\\', '\\\\').replace('"', '\\"') + '"'


def uid_set(uids):
    """[1,2,3,7] -> '1:3,7'"""
    out, uids = [], sorted(uids)
    i = 0
    while i < len(uids):
        j = i
        while j + 1 < len(uids) and uids[j + 1] == uids[j] + 1:
            j += 1
        out.append(str(uids[i]) if i == j else f'{uids[i]}:{uids[j]}')
        i = j + 1
    return ','.join(out)


def count_set(s):
    """'1:3,7' -> 4"""
    return sum(abs(int(b or a) - int(a)) + 1 for a, _, b in (part.partition(':') for part in s.split(',')))


def text_of(data):
    return ' '.join(d.decode('utf-8', 'replace') if isinstance(d, bytes) else str(d) for d in data or [] if d)


def secure():
    """Checks we are really talking to Yahoo. Python from python.org has no certificate list on a Mac until an
    extra step is run, so there we also use the one that comes with macOS."""
    context = ssl.create_default_context()
    if MAC and os.path.exists('/etc/ssl/cert.pem'):
        context.load_verify_locations('/etc/ssl/cert.pem')
    return context


LOST = (imaplib.IMAP4.abort, OSError, ssl.SSLError)


class Mailbox:
    def __init__(self, user, password):
        self.user, self._password = user, password
        self.conn = self.selected = None
        self.host = ''
        self.connect()

    def connect(self):
        self.close()
        problem = None
        for host, port in SERVERS:
            try:
                conn = imaplib.IMAP4_SSL(host, port, ssl_context=secure(), timeout=90)
            except OSError as e:
                problem = e
                continue
            try:
                conn.login(self.user, self._password)
            except imaplib.IMAP4.error as e:
                msg = text_of(e.args)
                if TOO_MANY.search(msg):
                    raise TooMany(msg)
                if re.search(r'AUTHENTICATIONFAILED|invalid|credential|password|LOGIN', msg, re.I) and \
                        not isinstance(e, imaplib.IMAP4.abort) and not re.search(r'UNAVAILABLE|SERVERBUG', msg):
                    raise UserError('Yahoo did not accept that sign-in. Use your full Yahoo address and an app '
                                    f'password, not your normal password. Yahoo said: {msg}')
                problem = e
                continue
            # Ask again now: servers offer more once signed in, and Python may remember only the first answer.
            self.conn, self.host, self.selected = conn, host, None
            answer = text_of(self.ok(conn.capability(), 'checking what the server can do'))
            self.caps = set(answer.upper().split())
            limit = next((int(c[13:]) for c in self.caps if re.fullmatch(r'MESSAGELIMIT=\d+', c)), BATCH_READ)
            self.read_size, self.move_size = min(BATCH_READ, limit), min(BATCH_MOVE, limit)
            return
        raise UserError(f'Could not connect to Yahoo. Check your internet connection and try again. ({problem})')

    def close(self):
        if self.conn:
            try:
                self.conn.logout()
            except Exception:
                pass
        self.conn = None

    def ok(self, result, doing):
        typ, data = result
        if typ != 'OK':
            if TOO_MANY.search(text_of(data)):
                raise TooMany(text_of(data))
            raise UserError(f'Yahoo refused while {doing}: {text_of(data) or typ}')
        return data

    def folders(self):
        """[(name, flags)] and remembers Yahoo's separator."""
        out, self.sep = [], '/'
        for item in self.ok(self.conn.list(), 'listing folders'):
            if not item:
                continue
            line = b' '.join(item) if isinstance(item, tuple) else item
            m = re.match(r'\((.*?)\) (?:"(.)"|NIL) (?:\{\d+\} )?(.+)$', line.decode('utf-8', 'replace'))
            if not m:
                continue
            flags, sep, name = m.groups()
            self.sep = sep or self.sep
            if name.startswith('"'):
                name = re.sub(r'\\(.)', r'\1', name[1:-1])
            if '\\noselect' not in flags.lower():
                out.append((utf7_decode(name), flags.lower()))
        self.known = out
        return out

    def trash(self):
        folders = self.folders()
        for name, flags in folders:
            if '\\trash' in flags:
                return name
        for name, _ in folders:
            if name.lower() in ('trash', 'deleted', 'deleted items', 'deleted messages'):
                return name
        raise UserError('Could not find your Trash folder, so nothing was deleted.')

    def open(self, folder, write=False):
        """Returns the folder's id stamp (UIDVALIDITY); email ids are only good while it stays the same."""
        if self.selected != (folder, write):
            self.selected = None
            data = self.ok(self.conn.select(quoted(folder), readonly=not write), f'opening "{folder}"')
            self.exists = int(data[0] or 0)
            self.validity = text_of(self.conn.response('UIDVALIDITY')[1])
            self.selected = (folder, write)
        return self.validity

    def read(self, lo, hi):
        """{id: (info line, headers)} for emails number lo to hi in the open folder, oldest first.
        Yahoo caps how many emails one answer may hold (searches stop at 1,000 without saying so),
        so emails are asked for by position, and any block that comes back short is asked for in halves."""
        rows = {uid: (info, heads) for uid, info, heads in self.headers(lo, hi)}
        if len(rows) < hi - lo + 1 and hi - lo >= 20:
            mid = (lo + hi) // 2
            rows.update(self.read(lo, mid))
            rows.update(self.read(mid + 1, hi))
        return rows

    def headers(self, lo, hi):
        """Yields (uid, info line, {header: value}) without marking anything as read."""
        want = '(UID FLAGS RFC822.SIZE INTERNALDATE BODY.PEEK[HEADER.FIELDS (FROM SUBJECT)])'
        data = self.ok(self.conn.fetch(f'{lo}:{hi}', want), 'reading emails')
        i = 0
        while i < len(data):
            item, i = data[i], i + 1
            if isinstance(item, tuple):
                info, raw = item[0].decode('ascii', 'replace'), item[1]
                if i < len(data) and isinstance(data[i], bytes):
                    info, i = info + ' ' + data[i].decode('ascii', 'replace'), i + 1
            elif item:
                info, raw = item.decode('ascii', 'replace'), b''
            else:
                continue
            m = re.search(r'\bUID (\d+)', info)
            if not m:
                continue
            heads = {}
            text = re.sub(r'\r?\n[ \t]+', ' ', raw.decode('utf-8', 'replace'))
            for line in text.splitlines():
                k, colon, v = line.partition(':')
                if colon:
                    heads.setdefault(k.strip().lower(), v.strip())
            yield int(m.group(1)), info, heads

    def ensure_folder(self, path, have):
        """The folder for ['2023', 'Schwab'], created level by level where missing. have: {lowercase name: name}"""
        full = ''
        for part in path:
            full += (self.sep if full else '') + part.replace(self.sep, '-')
            if full.lower() not in have:
                self.ok(self.conn.create(quoted(full)), f'creating the folder "{full}"')
                self.conn.subscribe(quoted(full))
                have[full.lower()] = full
            full = have[full.lower()]
        return full

    def move(self, uids, dest):
        """Moves ids out of the open folder. Returns how many were really there to move."""
        for code in ('COPYUID', 'EXPUNGE', 'VANISHED'):
            self.conn.untagged_responses.pop(code, None)
        ids = uid_set(uids)
        if 'MOVE' in self.caps:
            self.ok(self.conn.uid('MOVE', ids, quoted(dest)), f'moving mail to "{dest}"')
        elif 'UIDPLUS' in self.caps:
            self.ok(self.conn.uid('COPY', ids, quoted(dest)), f'copying mail to "{dest}"')
            self.ok(self.conn.uid('STORE', ids, '+FLAGS.SILENT', r'(\Deleted)'), 'moving mail')
            self.ok(self.conn.uid('EXPUNGE', ids), 'moving mail')
        else:
            raise UserError('This mail server has no safe way to move mail, so nothing was changed.')
        gone = len(self.conn.untagged_responses.pop('EXPUNGE', None) or [])
        copied = 0
        for line in self.conn.untagged_responses.pop('COPYUID', None) or []:
            parts = text_of([line]).split()
            if len(parts) >= 3:
                copied += count_set(parts[2])
        return copied or gone


# ------------------------------ the work ------------------------------

class App:
    def __init__(self):
        self.box = None
        self.lock = threading.Lock()        # one conversation with Yahoo at a time
        self.scan = None
        self.job = {'state': 'idle'}
        self.stop = False

    def need_box(self):
        if not self.box:
            raise UserError('Sign in first.')
        return self.box

    def fresh(self):
        """The connection, reopened if Yahoo closed it while idle."""
        box = self.need_box()
        try:
            box.conn.noop()
        except (*LOST, imaplib.IMAP4.error, AttributeError):
            box.connect()
        return box

    # ----- background jobs -----
    def start(self, kind, fn, *args):
        if self.box is None:
            raise UserError('Sign in first.')
        if not self.lock.acquire(blocking=False):
            raise UserError('Still working on the last request. Wait for it to finish.')
        self.stop = False
        self.job = {'state': 'running', 'kind': kind, 'done': 0, 'total': 0, 'text': 'Starting...'}

        def run():
            job = self.job
            try:
                job['result'] = fn(job, *args)
                job['state'] = 'done'
            except UserError as e:
                job.update(state='error', error=str(e))
            except (*LOST, imaplib.IMAP4.error) as e:
                job.update(state='error', error=f'The connection to Yahoo was interrupted. Try again. ({e})')
            except Exception as e:
                job.update(state='error', error=f'Unexpected problem: {type(e).__name__}: {e}')
            finally:
                self.lock.release()
        threading.Thread(target=run, daemon=True).start()

    def do_scan(self, job, folder, before, limit):
        box = self.fresh()
        validity = box.open(folder)
        box.selected = None                              # always recount on the next open
        in_folder = box.exists
        senders, seen, fits, own, tries = {}, set(), 0, 0, 0
        me, hi, throttled = box.user.lower(), in_folder, ''
        job['total'] = in_folder
        # One pass, newest first. Emails deleted elsewhere meanwhile can't make us skip any in this direction.
        while hi > 0 and not self.stop and not (limit and fits >= limit):
            lo = max(1, hi - box.read_size + 1)
            try:
                if box.open(folder) != validity:
                    raise UserError('Yahoo renumbered this folder during the scan. Scan again.')
                block = box.read(lo, hi)
            except TooMany as e:
                throttled = str(e)
                break
            except LOST as e:
                tries += 1
                if TOO_MANY.search(str(e)):
                    throttled = str(TooMany(e))
                    break
                if tries > 5:
                    raise
                job['text'] = 'Yahoo closed the connection. Reconnecting...'
                time.sleep(2 * tries)
                try:
                    box.connect()
                except UserError as e:
                    if not seen:
                        raise
                    throttled = str(e)                   # keep what was read so far
                    break
                continue
            tries = 0
            for uid in sorted(block.keys() - seen, reverse=True):
                info, heads = block[uid]
                seen.add(uid)
                when = re.search(r'INTERNALDATE "([^"]+)"', info)
                if before and not (when and arrival_day(when[1]) < before):
                    continue
                if limit and fits >= limit:
                    break
                fits += 1
                addr, name = parse_from(heads.get('from', ''))
                if addr == me:
                    own += 1
                    continue
                s = senders.setdefault(addr or '(no sender)', {'names': Counter(), 'mail': {}})
                if name:
                    s['names'][name] += 1
                size = re.search(r'RFC822\.SIZE (\d+)', info)
                flags = re.search(r'FLAGS \(([^)]*)\)', info)
                s['mail'][uid] = (parse_date(when[1]) if when else 0, int(size[1]) if size else 0,
                                  '\\seen' not in (flags[1].lower() if flags else ''),
                                  decode_header(heads.get('subject', ''))[:150])
            hi = lo - 1
            job.update(done=in_folder - hi, text=f'Read {in_folder - hi:,} of {in_folder:,} emails, '
                                                 f'{len(senders):,} senders so far')
            time.sleep(PAUSE)
        early = hi > 0 and not (limit and fits >= limit)
        self.scan = {'user': box.user, 'host': box.host, 'at': time.time(), 'folder': folder, 'validity': validity,
                     'senders': senders, 'scanned': fits, 'in_folder': in_folder,
                     'before': before.isoformat() if before else '', 'own': own, 'stopped': early,
                     'read': in_folder - hi, 'throttled': throttled, 'capped': box.host == 'imap.mail.yahoo.com',
                     'limited': bool(limit and fits >= limit and hi > 0),
                     'short': 0 if hi > 0 else max(0, in_folder - len(seen))}
        self.save_scan()
        return True

    # The last scan is kept for 12 hours so reopening the program does not have to ask Yahoo again.
    # On Windows it is encrypted like the password. Elsewhere the file is readable only by this account.
    def save_scan(self):
        try:
            rec = {**self.scan, 'senders': {a: [s['names'], [[u, *m] for u, m in s['mail'].items()]]
                                            for a, s in self.scan['senders'].items()}}
            raw = gzip.compress(json.dumps(rec).encode(), 5)
            DATA.mkdir(parents=True, exist_ok=True)
            tmp = DATA / 'scan.tmp'
            tmp.write_bytes(dpapi(raw, True) if WINDOWS else raw)
            os.replace(tmp, DATA / 'scan.dat')
        except Exception:
            drop_scan()                                  # only a convenience

    def load_scan(self):
        """The saved scan if it is recent and for this account, else None."""
        try:
            raw = (DATA / 'scan.dat').read_bytes()
            rec = json.loads(gzip.decompress(dpapi(raw, False) if WINDOWS else raw))
            if time.time() - rec['at'] < SCAN_KEPT and (rec['user'], rec['host']) == (self.box.user, self.box.host):
                rec['senders'] = {a: {'names': Counter(n), 'mail': {m[0]: tuple(m[1:]) for m in mail}}
                                  for a, (n, mail) in rec['senders'].items()}
                return rec
        except FileNotFoundError:
            return None
        except Exception:
            pass
        drop_scan()
        return None

    def saved_info(self):
        rec = self.load_scan()
        return rec and {k: rec[k] for k in ('at', 'folder', 'in_folder', 'before', 'read')}

    def scan_view(self):
        if not self.scan:
            return None
        rows = []
        for addr, s in self.scan['senders'].items():
            mail = s['mail'].values()
            if not mail:
                continue
            latest = max(mail, key=lambda m: m[0])
            rows.append({'email': addr, 'name': friendly_name(addr, s['names']), 'count': len(mail),
                         'unread': sum(m[2] for m in mail), 'size': sum(m[1] for m in mail),
                         'latest': latest[0], 'subject': latest[3],
                         'builtin': in_protected_domain(addr),
                         'protected': is_protected(addr) or '@' not in addr,
                         'financial': bool(FINANCIAL.search(addr.rpartition('@')[2])),
                         'suggested': bool(AUTOMATED.search(addr.partition('@')[0]))})
        return {**{k: v for k, v in self.scan.items() if k != 'senders'}, 'rows': rows}

    def mail_of(self, addr):
        s = (self.scan or {}).get('senders', {}).get(addr)
        mail = sorted(map(tuple, s['mail'].values()), reverse=True) if s else []
        return {'total': len(mail), 'mail': mail[:300]}

    def do_move(self, job, items, delete, nest):
        scan = self.scan
        if not scan:
            raise UserError('Scan first.')
        plan = []
        for it in items:
            addr = str(it.get('email', ''))
            if '@' not in addr or is_protected(addr):
                raise UserError(f'{addr} is protected and cannot be moved.')
            if addr not in scan['senders']:
                raise UserError(f'{addr} is not in this scan.')
            plan.append((addr, None if delete else folder_path(nest, it.get('folder'))))
        box = self.fresh()
        if box.host != scan['host']:
            raise UserError('Yahoo moved us to a different server since the scan, so nothing was moved. Scan again.')
        trash = box.trash()
        # Senders going to the same place share batches, which means far fewer requests.
        have = {n.lower(): n for n, _ in box.known}
        before, groups = len(have), {}
        for addr, path in plan:
            dest = trash if delete else box.ensure_folder(path, have)
            if dest == scan['folder']:
                raise UserError(f'That mail is already in "{dest}".')
            groups.setdefault(dest, []).extend((uid, addr) for uid in scan['senders'][addr]['mail'])
        total = job['total'] = sum(map(len, groups.values()))
        doing, to = ('Deleting', 'to Trash') if delete else ('Moving', 'to folders')
        job['text'] = f'{doing} {total:,} emails...'
        moved = done = 0
        throttled = ''
        try:
            for dest, todo in groups.items():
                todo.sort()
                for i in range(0, len(todo), box.move_size):
                    if self.stop:
                        break
                    if box.open(scan['folder'], write=True) != scan['validity']:
                        raise UserError('Yahoo renumbered this folder since the scan. Nothing more was moved. Scan again.')
                    part = todo[i:i + box.move_size]
                    moved += box.move([uid for uid, _ in part], dest)
                    for uid, addr in part:
                        scan['senders'][addr]['mail'].pop(uid, None)
                    done += len(part)
                    scan['in_folder'] -= len(part)
                    job.update(done=done, text=f'{doing}: {done:,} of {total:,} emails moved {to}')
                    time.sleep(PAUSE)
        except TooMany as e:
            throttled = str(e)
        finally:
            self.save_scan()
        return {'moved': moved, 'skipped': done - moved, 'stopped': done < total, 'throttled': throttled,
                'folders': sort_folders(have.values()) if len(have) > before else None}


def drop_scan():
    (DATA / 'scan.dat').unlink(missing_ok=True)


MONTHS = 'Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec'.split()


def arrival_day(s):
    """The date part of '05-Jan-2020 10:00:00 +0000'."""
    d, mon, y = s.split()[0].split('-')
    return date(int(y), MONTHS.index(mon.title()) + 1, int(d))


def parse_date(s):
    m = re.match(r'\s*(\d+)-(\w{3})-(\d{4}) (\d\d):(\d\d):(\d\d) ([+-]\d{4})', s)
    if not m or m.group(2).title() not in MONTHS:
        return 0
    d, mon, y, hh, mm, ss, tz = m.groups()
    off = (int(tz[1:3]) * 60 + int(tz[3:])) * (60 if tz[0] == '+' else -60)
    try:
        return int((datetime(int(y), MONTHS.index(mon.title()) + 1, int(d), int(hh), int(mm), min(int(ss), 59))
                    - datetime(1970, 1, 1)).total_seconds()) - off
    except ValueError:
        return 0


# ------------------------------ page server (this computer only) ------------------------------

app = App()
TOKEN = secrets.token_urlsafe(24)
server = None


def api_state(_):
    saved = load_json('login.json', None) if CAN_REMEMBER else None
    return {'version': VERSION, 'user': app.box.user if app.box else '', 'canRemember': CAN_REMEMBER, 'mac': MAC,
            'savedUser': saved['user'] if saved else '',
            'saved': app.saved_info() if app.box else None}


def sort_folders(names):
    return sorted(names, key=lambda n: (n.lower() != 'inbox', n.lower()))


def folder_list(box):
    return sort_folders(n for n, _ in box.folders())


def api_login(a):
    if a.get('saved'):
        got = saved_login()
        if not got:
            raise UserError('The saved password could not be read. Type it again.')
        user, password = got
    else:
        user = str(a.get('user', '')).strip()
        password = re.sub(r'\s+', '', str(a.get('password', '')))    # Yahoo shows it with spaces
        if '@' not in user or not password or not (user + password).isascii():
            raise UserError('Enter your full Yahoo address and the app password.')
    with app.lock:
        app.box, app.scan = Mailbox(user, password), None
        folders = folder_list(app.box)
    note = ''
    if a.get('remember') and CAN_REMEMBER:
        try:
            remember_login(user, password)
        except Exception:
            note = 'Signed in, but this computer could not save the password.'
    return {**api_state(a), 'folders': folders, 'note': note}


def api_logout(a):
    with app.lock:
        if app.box:
            app.box.close()
        app.box = app.scan = None
        drop_scan()
    if a.get('forget'):
        forget_login()
    return api_state(a)


def api_folders(_):
    with app.lock:
        return folder_list(app.fresh())


def api_scan(a):
    before = date.fromisoformat(a['before']) if a.get('before') else None
    app.start('scan', app.do_scan, str(a.get('folder') or 'INBOX'), before, max(0, int(a.get('limit') or 0)))


def api_move(a):
    app.start('move', app.do_move, list(a.get('items') or []), bool(a.get('delete')),
              str(a.get('nest') or ''))


def api_usescan(_):
    with app.lock:
        app.need_box()
        app.scan = app.load_scan()
    if not app.scan:
        raise UserError('That saved scan has expired. Run a new scan.')


def api_protect(a):
    addr = str(a.get('email', '')).lower()
    s = set(settings['protected'])
    (s.add if a.get('on') else s.discard)(addr)
    settings['protected'] = sorted(s)
    save_json('settings.json', settings)
    return app.scan_view()


def api_stop(_):
    app.stop = True


def api_quit(_):
    threading.Timer(0.4, server.shutdown).start()


API = {'state': api_state, 'login': api_login, 'logout': api_logout, 'folders': api_folders, 'scan': api_scan,
       'move': api_move, 'protect': api_protect, 'stop': api_stop, 'quit': api_quit,
       'usescan': api_usescan,
       'job': lambda a: app.job, 'results': lambda a: app.scan_view(), 'mail': lambda a: app.mail_of(a.get('email'))}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, code, body, kind):
        self.send_response(code)
        self.send_header('Content-Type', kind + '; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('X-Frame-Options', 'DENY')
        self.end_headers()
        self.wfile.write(body)

    def local(self):
        return self.headers.get('Host') == f'127.0.0.1:{server.server_port}'

    def do_GET(self):
        path, _, query = self.path.partition('?')
        if path != '/' or not self.local() or not hmac.compare_digest(query.encode(), TOKEN.encode()):
            return self.send(403, b'Open this page from the Yahoo Mail Cleanup starter.', 'text/plain')
        page = (HERE / 'page.html').read_text('utf-8').replace('{{LOGO}}', (HERE / 'logo.svg').read_text('utf-8')).replace('{{TOKEN}}', html.escape(TOKEN))
        self.send(200, page.encode(), 'text/html')

    def do_POST(self):
        name = self.path.rpartition('/')[2]
        if not self.local() or not hmac.compare_digest((self.headers.get('X-Token') or '').encode(), TOKEN.encode()) \
                or name not in API:
            return self.send(403, b'{"error":"Not allowed."}', 'application/json')
        try:
            n = int(self.headers.get('Content-Length') or 0)
            out = {'ok': API[name](json.loads(self.rfile.read(n) or b'{}'))}
        except UserError as e:
            out = {'error': str(e)}
        except (*LOST, imaplib.IMAP4.error) as e:
            out = {'error': f'The connection to Yahoo was interrupted. Try again. ({e})'}
        except Exception as e:
            out = {'error': f'Unexpected problem: {type(e).__name__}: {e}'}
        self.send(200, json.dumps(out).encode(), 'application/json')


def main():
    global server
    if not WINDOWS:
        os.umask(0o077)                                  # files we write are for this account only
    for old in ('undo.json', 'account.json'):            # left by versions that had Undo
        (DATA / old).unlink(missing_ok=True)
    server = ThreadingHTTPServer(('127.0.0.1', int(os.environ.get('YAHOO_CLEANUP_PORT') or 0)), Handler)
    server.daemon_threads = True
    url = f'http://127.0.0.1:{server.server_port}/?{TOKEN}'
    print(f'\n  Yahoo Mail Cleanup {VERSION} is running. Brought to you by PoquitoWare.\n\n  If your browser did not open, copy this address into it:\n'
          f'  {url}\n\n  Keep this window open while you work. Close it to quit.\n', flush=True)
    if not os.environ.get('YAHOO_CLEANUP_NO_BROWSER'):
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    if app.box:
        app.box.close()


if __name__ == '__main__':
    main()
