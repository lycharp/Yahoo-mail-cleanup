"""Yahoo Mail Cleanup 1.2

Runs only on this computer. Shows which senders fill a Yahoo folder, then moves the
senders you pick into folders, or to Yahoo's Trash (which Yahoo empties after 7 days).

Safety rules kept by this program:
  - Scanning opens the folder read-only.
  - Only emails counted by the scan are ever moved, and each one's sender is checked
    again just before it moves.
  - "Delete" means "move to Trash". Nothing is erased by this program.
  - Protected senders are refused here, not just hidden on the page.
"""
import base64, ctypes, email.header, email.utils, hmac, html, imaplib, json, os, re
import secrets, ssl, sys, threading, time, webbrowser
from collections import Counter
from datetime import date, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

VERSION = '1.2'

# The first is the server Yahoo gives for reading a whole mailbox; the everyday one
# shows only the newest 10,000 emails in a folder, so it is just the fallback.
SERVERS = [('export.imap.mail.yahoo.com', 993), ('imap.mail.yahoo.com', 993)]
if os.environ.get('YAHOO_CLEANUP_SERVER'):          # for testing against another mail server
    _h, _p = os.environ['YAHOO_CLEANUP_SERVER'].rsplit(':', 1)
    SERVERS = [(_h, int(_p))]

HERE = Path(__file__).resolve().parent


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
DATA = Path(os.environ.get('YAHOO_CLEANUP_DATA') or
            Path(os.environ.get('LOCALAPPDATA') or Path.home()) / 'YahooMailCleanup')

imaplib._MAXLINE = 50_000_000       # a big folder's list of ids arrives as one very long line


class UserError(Exception):
    """A problem worded for the person using the page."""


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


CAN_REMEMBER = sys.platform == 'win32'


def remember_login(user, password):
    save_json('login.json', {'user': user, 'secret': base64.b64encode(dpapi(password.encode(), True)).decode()})


def saved_login():
    rec = load_json('login.json', None)
    if not rec or not CAN_REMEMBER:
        return None
    try:
        return rec['user'], dpapi(base64.b64decode(rec['secret']), False).decode()
    except Exception:
        return None


def forget_login():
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
    n = re.sub(r'[\x00-\x1f\x7f"\\*%]', '', str(name or ''))
    return re.sub(r'\s+', ' ', re.sub(r'[/.]', '-', n) if '/' in n else n).strip()[:80]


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


def expand_set(s):
    out = []
    for part in s.split(','):
        a, _, b = part.partition(':')
        lo, hi = int(a), int(b or a)
        out.extend(range(lo, hi + 1) if lo <= hi else range(lo, hi - 1, -1))
    return out


def text_of(data):
    return ' '.join(d.decode('utf-8', 'replace') if isinstance(d, bytes) else str(d) for d in data or [] if d)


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
                conn = imaplib.IMAP4_SSL(host, port, ssl_context=ssl.create_default_context(), timeout=90)
            except OSError as e:
                problem = e
                continue
            try:
                conn.login(self.user, self._password)
            except imaplib.IMAP4.abort as e:
                problem = e
                continue
            except imaplib.IMAP4.error as e:
                msg = text_of(e.args)
                if re.search(r'AUTHENTICATIONFAILED|invalid|credential|password|LOGIN', msg, re.I) and \
                        not re.search(r'LIMIT|UNAVAILABLE|SERVERBUG', msg):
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

    def listing(self, lo, hi):
        """[(id, arrival day)] for emails number lo to hi in the open folder, oldest first.
        Yahoo caps how many emails one answer may hold (searches stop at 1,000 without saying so),
        so emails are asked for by position, and any block that comes back short is asked for in halves."""
        rows = {}
        for item in self.ok(self.conn.fetch(f'{lo}:{hi}', '(UID INTERNALDATE)'), 'listing emails'):
            line = (b' '.join(item) if isinstance(item, tuple) else item or b'').decode('ascii', 'replace')
            uid = re.search(r'\bUID (\d+)', line)
            when = re.search(r'INTERNALDATE "\s*(\d+)-(\w{3})-(\d{4})', line)
            if uid:
                day = date(int(when[3]), MONTHS.index(when[2].title()) + 1, int(when[1])) if when else None
                rows[int(uid[1])] = day
        if len(rows) < hi - lo + 1 and hi - lo >= 20:
            mid = (lo + hi) // 2
            rows.update(self.listing(lo, mid))
            rows.update(self.listing(mid + 1, hi))
        return sorted(rows.items())

    def ids_since(self, first):
        """Ids at or above first, in the open folder."""
        out, hi = [], self.exists
        while hi > 0:
            lo = max(1, hi - self.read_size + 1)
            got = [u for u, _ in self.listing(lo, hi)]
            out += [u for u in got if u >= first]
            if got and got[0] < first:
                break
            hi = lo - 1
        return sorted(set(out))

    def headers(self, uids, fields):
        """Yields (uid, info line, {header: value}) without marking anything as read."""
        want = f'(UID FLAGS RFC822.SIZE INTERNALDATE BODY.PEEK[HEADER.FIELDS ({fields})])'
        data = self.ok(self.conn.uid('FETCH', uid_set(uids), want), 'reading emails')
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

    def ensure_folder(self, name):
        for have, flags in self.folders():
            if have.lower() == name.lower():
                return have
        self.ok(self.conn.create(quoted(name)), f'creating the folder "{name}"')
        self.conn.subscribe(quoted(name))
        return name

    def next_uid(self, folder):
        data = self.ok(self.conn.status(quoted(folder), '(UIDNEXT)'), f'checking "{folder}"')
        m = re.search(r'UIDNEXT (\d+)', text_of(data))
        return int(m.group(1)) if m else 0

    def move(self, uids, dest):
        """Moves ids out of the open folder. Returns their new ids in dest, or None if the server did not say."""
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
        new = []
        for line in self.conn.untagged_responses.pop('COPYUID', None) or []:
            parts = text_of([line]).split()
            if len(parts) >= 3:
                new += expand_set(parts[2])
        return new or None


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
        # First list every email's id and date, newest first, then read the headers of those that fit.
        fits, listed, hi, tries = {}, set(), in_folder, 0
        while hi > 0 and not self.stop and not (limit and len(fits) > limit):
            job.update(done=in_folder - hi, total=in_folder,
                       text=f'Listing {folder}: {in_folder - hi:,} of {in_folder:,} emails')
            lo = max(1, hi - box.read_size + 1)
            try:
                if box.open(folder) != validity:
                    raise UserError('Yahoo renumbered this folder during the scan. Scan again.')
                block = box.listing(lo, hi)
            except LOST:
                tries += 1
                if tries > 5:
                    raise
                job['text'] = 'Yahoo closed the connection. Reconnecting...'
                time.sleep(2 * tries)
                box.connect()
                continue
            tries = 0
            listed.update(u for u, _ in block)
            fits.update((u, 1) for u, day in block if not before or (day and day < before))
            hi = lo - 1
        cut_short = hi > 0 and self.stop
        short = 0 if hi > 0 else max(0, in_folder - len(listed))
        uids = sorted(fits, reverse=True)                # newest first
        matched = len(uids)
        if limit:
            uids = uids[:limit]
        job['done'] = 0
        job['total'] = len(uids)
        senders, me, own, tries, i = {}, box.user.lower(), 0, 0, 0
        while i < len(uids) and not self.stop:
            part = uids[i:i + box.read_size]
            try:
                if box.open(folder) != validity:
                    raise UserError('Yahoo renumbered this folder during the scan. Scan again.')
                rows = list(box.headers(part, 'FROM SUBJECT'))
            except LOST:
                tries += 1
                if tries > 5:
                    raise
                job['text'] = 'Yahoo closed the connection. Reconnecting...'
                time.sleep(2 * tries)
                box.connect()
                continue
            tries = 0
            for uid, info, heads in rows:
                addr, name = parse_from(heads.get('from', ''))
                if addr == me:
                    own += 1
                    continue
                s = senders.setdefault(addr or '(no sender)', {'names': Counter(), 'mail': {}})
                if name:
                    s['names'][name] += 1
                when = re.search(r'INTERNALDATE "([^"]+)"', info)
                size = re.search(r'RFC822\.SIZE (\d+)', info)
                flags = re.search(r'FLAGS \(([^)]*)\)', info)
                s['mail'][uid] = (parse_date(when.group(1)) if when else 0, int(size.group(1)) if size else 0,
                                  '\\seen' not in (flags.group(1).lower() if flags else ''),
                                  decode_header(heads.get('subject', ''))[:150])
            i += len(part)
            job.update(done=i, text=f'Read {i:,} of {len(uids):,} emails, {len(senders):,} senders so far')
        self.scan = {'folder': folder, 'validity': validity, 'senders': senders, 'scanned': i, 'in_folder': in_folder,
                     'before': before.isoformat() if before else '', 'own': own, 'stopped': cut_short or i < len(uids), 'capped': box.host == 'imap.mail.yahoo.com',
                     'limited': bool(limit and matched > limit), 'short': short}
        return True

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
        mail = sorted(s['mail'].values(), reverse=True) if s else []
        return {'total': len(mail), 'mail': mail[:300]}

    def do_move(self, job, items, delete):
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
            folder = '' if delete else clean_folder(it.get('folder'))
            if not delete and not folder:
                raise UserError('A folder name is empty.')
            if not delete and folder.lower() in RESERVED:
                raise UserError(f'"{folder}" is one of Yahoo\'s own folders. Pick another name.')
            plan.append((addr, folder))
        box = self.fresh()
        trash = box.trash()
        if delete and scan['folder'] == trash:
            raise UserError('That mail is already in Trash.')
        job['total'] = sum(len(scan['senders'][a]['mail']) for a, _ in plan)
        doing, to = ('Deleting', 'to Trash') if delete else ('Moving', 'to folders')
        job['text'] = f"{doing} {job['total']:,} emails..."
        undo = {'at': time.time(), 'delete': delete, 'source': scan['folder'], 'moves': []}
        moved, skipped, made = 0, 0, {}
        for addr, want in plan:
            if self.stop:
                break
            if delete:
                dest = trash
            else:
                if want.lower() not in made:
                    made[want.lower()] = box.ensure_folder(want)
                dest = made[want.lower()]
            if dest == scan['folder']:
                raise UserError(f'That mail is already in "{dest}".')
            mail = scan['senders'][addr]['mail']
            todo = sorted(mail)
            for i in range(0, len(todo), box.move_size):
                if self.stop:
                    break
                part = todo[i:i + box.move_size]
                if box.open(scan['folder'], write=True) != scan['validity']:
                    raise UserError('Yahoo renumbered this folder since the scan. Nothing more was moved. Scan again.')
                # Check each email is still there and still from this sender.
                sure = {u: h.get('message-id', '') for u, _, h in box.headers(part, 'FROM MESSAGE-ID')
                        if parse_from(h.get('from', ''))[0] == addr}
                skipped += len(part) - len(sure)
                if sure:
                    first_new = box.next_uid(dest)
                    # Written before the move, so an interrupted move can still be undone.
                    entry = {'email': addr, 'dest': dest, 'uids': None, 'since': first_new,
                             'ids': [m for m in sure.values() if m], 'count': len(sure)}
                    undo['moves'].append(entry)
                    save_json('undo.json', undo)
                    new = box.move(sorted(sure), dest)
                    if new:
                        entry.update(uids=new, ids=[])
                        save_json('undo.json', undo)
                    moved += len(sure)
                for u in part:
                    mail.pop(u, None)
                job.update(done=job['done'] + len(part), text=f"{doing}: {moved:,} of {job['total']:,} emails moved {to}")
        return {'moved': moved, 'skipped': skipped, 'stopped': self.stop, 'delete': delete}

    def undo_info(self):
        u = load_json('undo.json', None)
        if not u or not u['moves'] or time.time() - u['at'] > 7 * 86400:
            return None
        return {'at': u['at'], 'delete': u['delete'], 'source': u['source'],
                'count': sum(m['count'] for m in u['moves']), 'senders': len({m['email'] for m in u['moves']})}

    def do_undo(self, job):
        u = load_json('undo.json', None)
        if not u or not u['moves']:
            raise UserError('There is nothing to undo.')
        box = self.fresh()
        job['total'] = sum(m['count'] for m in u['moves'])
        job['text'] = f"Putting back {job['total']:,} emails..."
        back = missing = 0
        while u['moves']:
            m = u['moves'][-1]
            box.selected = None
            box.open(m['dest'], write=True)
            cand = m['uids'] or box.ids_since(m['since'])
            sure = []
            ids = set(m['ids'])
            for i in range(0, len(cand), box.read_size):
                for uid, _, h in box.headers(cand[i:i + box.read_size], 'FROM MESSAGE-ID'):
                    if parse_from(h.get('from', ''))[0] == m['email'] and (m['uids'] or h.get('message-id') in ids):
                        sure.append(uid)
            for i in range(0, len(sure), box.move_size):
                box.move(sure[i:i + box.move_size], u['source'])
            back += len(sure)
            missing += m['count'] - len(sure)
            u['moves'].pop()
            save_json('undo.json', u)
            job.update(done=back + missing, text=f"Put back {back:,} of {job['total']:,} emails")
        self.scan = None                                 # ids changed, so the old scan no longer fits
        return {'back': back, 'missing': missing}


MONTHS = 'Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec'.split()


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
    return {'version': VERSION, 'user': app.box.user if app.box else '', 'canRemember': CAN_REMEMBER,
            'savedUser': saved['user'] if saved else '', 'undo': app.undo_info() if app.box else None}


def folder_list(box):
    names = [n for n, _ in box.folders()]
    return sorted(names, key=lambda n: (n.lower() != 'inbox', n.lower()))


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
        if app.box and app.box.user != user:
            (DATA / 'undo.json').unlink(missing_ok=True)
        app.box, app.scan = Mailbox(user, password), None
        folders = folder_list(app.box)
    last = load_json('account.json', '')
    if last and last != user:
        (DATA / 'undo.json').unlink(missing_ok=True)     # another account's undo must never run here
    save_json('account.json', user)
    note = ''
    if a.get('remember') and CAN_REMEMBER:
        try:
            remember_login(user, password)
        except Exception:
            note = 'Signed in, but Windows could not save the password.'
    return {**api_state(a), 'folders': folders, 'note': note}


def api_logout(a):
    with app.lock:
        if app.box:
            app.box.close()
        app.box = app.scan = None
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
    app.start('move', app.do_move, list(a.get('items') or []), bool(a.get('delete')))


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
       'undo': lambda a: app.start('undo', app.do_undo), 'undoinfo': lambda a: app.undo_info(),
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
        page = (HERE / 'page.html').read_text('utf-8').replace('{{TOKEN}}', html.escape(TOKEN))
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
    server = ThreadingHTTPServer(('127.0.0.1', int(os.environ.get('YAHOO_CLEANUP_PORT') or 0)), Handler)
    server.daemon_threads = True
    url = f'http://127.0.0.1:{server.server_port}/?{TOKEN}'
    print(f'\n  Yahoo Mail Cleanup {VERSION} is running.\n\n  If your browser did not open, copy this address into it:\n'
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
