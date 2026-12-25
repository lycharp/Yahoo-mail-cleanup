"""Builds dist/YahooMailCleanup.zip: the program plus its own copy of Python for Windows."""
import io, urllib.request, zipfile
from pathlib import Path

PY = '3.13.17'
URL = f'https://api.nuget.org/v3-flatcontainer/python/{PY}/python.{PY}.nupkg'   # the Python project's official package
SKIP = ('tools/include/', 'tools/libs/', 'tools/Lib/ensurepip/', 'tools/Lib/site-packages/pip', 'tools/Lib/idlelib/',
        'tools/Lib/venv/', 'tools/Lib/pydoc_data/', 'tools/Lib/tkinter/', 'tools/Lib/unittest/', 'tools/Lib/_pyrepl/')
ROOT = Path(__file__).resolve().parent
TOP = 'YahooMailCleanup/'

(ROOT / 'dist').mkdir(exist_ok=True)
source = zipfile.ZipFile(io.BytesIO(urllib.request.urlopen(URL, timeout=120).read()))
with zipfile.ZipFile(ROOT / 'dist/YahooMailCleanup.zip', 'w', zipfile.ZIP_DEFLATED) as out:
    for name in ['Start Yahoo Cleanup.bat', 'Get Started.txt', 'app/yahoo_cleanup.py', 'app/page.html', 'app/protected.txt']:
        if (ROOT / name).exists():
            out.write(ROOT / name, TOP + name)
    for name in source.namelist():
        if name.startswith('tools/') and not name.startswith(SKIP) and not name.endswith('/'):
            out.writestr(TOP + 'python/' + name[6:], source.read(name))
print('dist/YahooMailCleanup.zip', (ROOT / 'dist/YahooMailCleanup.zip').stat().st_size // 1_000_000, 'MB')
