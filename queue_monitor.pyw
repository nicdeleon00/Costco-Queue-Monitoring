"""
Queue Monitor (Windows only)

Single file. Double-click queue_monitor.pyw to run it (no console window).
On first run it installs its one dependency, pywinauto, by itself.

- Opens Chrome profiles in batches of 5. After each batch, solve any captchas,
  then press Continue to load the next batch.
- Each profile gets a fixed spot on screen (spot 1-6 in a 3x2 grid).
  When you press Continue, the finished batch is parked off-screen; click the
  row and press Show to bring it back.
- Every N seconds, reads each window's progress %, time left, and queue IDs,
  shows them in a table with a live progress bar, and appends each check to
  queue_log.csv next to this file.
"""
import csv, importlib, json, math, os, queue, re, subprocess, sys, threading, time
import ctypes
from ctypes import wintypes
from datetime import datetime
from pathlib import Path
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

BATCH_SIZE = 5
GRID_COLS, GRID_ROWS = 3, 2
DEFAULT_CHECK_SECONDS = 60
LOG_PATH = Path(__file__).resolve().parent / 'queue_log.csv'

# ---------- queue page parsing ----------
ID = re.compile(r'\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b|\bQ-[A-Za-z0-9-]+\b', re.I)
# "more than an hour", "under an hour", "about 2 hours", "1 hour and 15 minutes"
PHRASE = re.compile(
    r'\b(?:(?:more|less)\s+than|over|under|about|around|approximately|almost|nearly)\s+an?\s+hour\b'
    r'|\b(?:an?\s+hour|\d+\s*(?:hours?|hrs?|minutes?|mins?))(?:\s+and\s+\d+\s*(?:minutes?|mins?))?\b', re.I)
TIMER = re.compile(r'\b\d{1,3}:\d{2}(?::\d{2})?\b|\b\d+\s*(?:hours?|minutes?|seconds?|hrs?|mins?|secs?)(?:\s+(?:and\s+)?\d+\s*(?:hours?|minutes?|seconds?|hrs?|mins?|secs?))*', re.I)
PCT = re.compile(r'(?<![\d.])(\d{1,3}(?:\.\d+)?)\s*%')


def pick_timer(body):
    found = list(dict.fromkeys(m.group(0).strip() for m in PHRASE.finditer(body)))
    if not found:
        found = list(dict.fromkeys(TIMER.findall(body)))
    if not found:
        return 'Not found'
    if len(found) == 1:
        return found[0]
    # The queue reports time left as "... an hour" wording; prefer that over other "N minutes" text.
    hourish = [f for f in found if 'hour' in f.lower()]
    if len(hourish) == 1:
        return hourish[0]
    return 'Ambiguous: ' + ' | '.join(found[:3])


# ---------- Chrome profiles ----------
def user_data_dir() -> Path:
    return Path(os.environ["LOCALAPPDATA"]) / "Google" / "Chrome" / "User Data"


def find_chrome():
    candidates = [
        Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google/Chrome/Application/chrome.exe",
        Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")) / "Google/Chrome/Application/chrome.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Google/Chrome/Application/chrome.exe",
    ]
    for c in candidates:
        if c.exists():
            return str(c)
    return None


def load_profiles(base: Path):
    state = json.loads((base / "Local State").read_text(encoding="utf-8"))
    cache = state.get("profile", {}).get("info_cache", {})
    return [(folder, info.get("name", folder)) for folder, info in cache.items()]


def natural_key(item):
    folder = item[0]
    num = "".join(ch for ch in folder if ch.isdigit())
    return (folder.split(" ")[0], int(num) if num else -1)


def is_profile_active(base: Path, folder: str) -> bool:
    """True if Chrome appears to hold this profile's LOCK file (heuristic)."""
    lock_path = base / folder / "LOCK"
    if not lock_path.exists():
        return False
    try:
        with open(lock_path, "r+b") as f:
            import msvcrt
            try:
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                return True
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
        return False
    except OSError:
        return True


# ---------- Windows window helpers ----------
user32 = ctypes.windll.user32
HWND = wintypes.HWND
user32.IsWindow.argtypes = [HWND]
user32.ShowWindow.argtypes = [HWND, ctypes.c_int]
user32.MoveWindow.argtypes = [HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.BOOL]
user32.SetForegroundWindow.argtypes = [HWND]
WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, HWND, wintypes.LPARAM)
SW_RESTORE = 9
VK_MENU = 0x12


kernel32 = ctypes.windll.kernel32
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]


def process_name(hwnd):
    """Executable name (lowercase, e.g. 'chrome.exe') that owns a window, or ''."""
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    handle = kernel32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return ''
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(1024)
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value).lower()
        return ''
    finally:
        kernel32.CloseHandle(handle)


def chrome_hwnds():
    found = []

    def cb(hwnd, _):
        if user32.IsWindowVisible(hwnd) and user32.GetWindowTextLengthW(hwnd) > 0:
            buf = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(hwnd, buf, 256)
            # Electron apps (Claude, Discord) use the same window class, so also check the process.
            if buf.value == "Chrome_WidgetWin_1" and process_name(hwnd) == "chrome.exe":
                found.append(hwnd)
        return True

    user32.EnumWindows(WNDENUMPROC(cb), 0)
    return found


def is_alive(hwnd):
    return bool(user32.IsWindow(hwnd))


def work_area():
    rect = wintypes.RECT()
    user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0)  # SPI_GETWORKAREA
    return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top


def slot_rect(slot):
    x0, y0, W, H = work_area()
    w, h = W // GRID_COLS, H // GRID_ROWS
    r, c = divmod(slot, GRID_COLS)
    return x0 + c * w, y0 + r * h, w, h


def place(hwnd, slot):
    x, y, w, h = slot_rect(slot)
    user32.ShowWindow(hwnd, SW_RESTORE)
    user32.MoveWindow(hwnd, x, y, w, h, True)


def park(hwnd):
    """Move a window just off the right edge so it stays alive (UIA still works) but isn't in the way."""
    x0, y0, W, H = work_area()
    user32.ShowWindow(hwnd, SW_RESTORE)
    user32.MoveWindow(hwnd, x0 + W + 40, y0, W // GRID_COLS, H // GRID_ROWS, True)


def focus(hwnd):
    user32.ShowWindow(hwnd, SW_RESTORE)
    # Tapping Alt first lets SetForegroundWindow succeed from a background app.
    user32.keybd_event(VK_MENU, 0, 0, 0)
    user32.SetForegroundWindow(hwnd)
    user32.keybd_event(VK_MENU, 0, 2, 0)


# ---------- reading queue pages ----------
def progress_value(node):
    """Progress percent (0-100) for a progressbar element, or None.

    On the queue page the bar is <div role="progressbar" aria-valuenow="51">,
    which UIA exposes as its RangeValue. Fallbacks: the fill's width relative
    to the bar, then any visible 'xx%' text.
    """
    try:
        v = float(node.iface_range_value.CurrentValue)
        if 0 <= v <= 100:
            return v
    except Exception:
        pass
    try:
        bar = node.rectangle()
        if bar.width() > 0:
            for kid in node.children():
                r = kid.rectangle()
                if r.width() > 0 and r.height() >= bar.height() * 0.5:
                    return round(100.0 * r.width() / bar.width(), 1)
    except Exception:
        pass
    try:
        m = PCT.search(node.window_text() or '')
        return float(m.group(1)) if m else None
    except Exception:
        return None


def is_devtools_text(s):
    """Text from Chrome DevTools' Elements panel (raw HTML), not page content."""
    return s.startswith('\xa0') or '<' in s or 'class=' in s


EVENT_ENDED = 'the event has ended'


def parse_page(title, records):
    """Turn a window's records into queue fields.

    Each record is a dict: control (UIA control type), automation_id, text,
    progress (0-100 or None; only set for progress bars). Works the same on live
    windows and on saved snapshots, so it can be tested offline.
    """
    parts = [title]
    by_id = {}
    progress = []
    for r in records:
        aid = r.get('automation_id')
        if aid == 'MainPart_lbWhichIsIn':
            by_id['time'] = (r.get('text') or '').strip()
        elif aid == 'MainPart_divProgressbar':
            by_id['bar'] = r.get('progress')
        if r.get('control') == 'ProgressBar' and r.get('progress') is not None:
            progress.append(r['progress'])
        s = (r.get('text') or '').strip()
        if s and s not in parts and not is_devtools_text(s):
            parts.append(s)
    body = '\n'.join(parts)
    ids = list(dict.fromkeys(ID.findall(body)))
    if by_id.get('bar') is not None:
        pct = by_id['bar']
    elif progress:
        pct = progress[0]
    else:
        pcts = list(dict.fromkeys(PCT.findall(body)))
        pct = float(pcts[0]) if len(pcts) == 1 else None
    ended = any(EVENT_ENDED in (r.get('text') or '').lower() for r in records)
    return {'title': title, 'ids': ids, 'pct': pct, 'ended': ended,
            'timer': by_id.get('time') or pick_timer(body), 'body': body}


def collect_records(win):
    """Read every UIA node under a live Chrome window into plain records."""
    records = []
    for node in win.descendants():
        rec = {'control': None, 'automation_id': None, 'text': '', 'progress': None}
        try:
            rec['control'] = node.element_info.control_type
        except Exception:
            pass
        try:
            rec['automation_id'] = node.element_info.automation_id
        except Exception:
            pass
        try:
            rec['text'] = node.window_text() or ''
        except Exception:
            pass
        if rec['control'] == 'ProgressBar':
            rec['progress'] = progress_value(node)
        records.append(rec)
    return records


def scan_hwnds(wanted):
    """Return {hwnd: {'title', 'ids', 'pct', 'timer', 'body'}} for the given Chrome window handles."""
    import comtypes
    from pywinauto import Desktop
    comtypes.CoInitialize()
    out = {}
    try:
        for win in Desktop(backend='uia').windows(class_name='Chrome_WidgetWin_1', visible_only=False):
            if win.handle not in wanted:
                continue
            try:
                out[win.handle] = parse_page(win.window_text(), collect_records(win))
            except Exception as e:
                out[win.handle] = {'error': str(e)}
    finally:
        comtypes.CoUninitialize()
    return out


def write_log(stamp, name, folder, ids, pct, timer):
    new = not LOG_PATH.exists()
    with open(LOG_PATH, 'a', newline='', encoding='utf-8-sig') as f:
        w = csv.writer(f)
        if new:
            w.writerow(['checked_at', 'profile', 'folder', 'queue_id', 'progress', 'time_left'])
        for q in (ids or ['']):
            w.writerow([stamp, name, folder, q, '' if pct is None else f'{pct:.1f}', timer])


# ---------- drawing helpers ----------
FONT = ('Segoe UI', 10)
FONT_B = ('Segoe UI', 10, 'bold')
FONT_PCT = ('Segoe UI', 12, 'bold')
FONT_TITLE = ('Segoe UI', 14, 'bold')
HEADER_H = 40
ROW_H = 56
CANVAS_W = 1100
BAR_X0, BAR_X1, BAR_H = 280, 500, 8
PCT_X = 600
PILL_X0, PILL_X1 = 640, 740
TIME_X = 768
CHECK_X = 960


def round_rect(c, x0, y0, x1, y1, r, **kw):
    r = max(0, min(r, (x1 - x0) / 2, (y1 - y0) / 2))
    pts = [x0 + r, y0, x1 - r, y0, x1, y0, x1, y0 + r, x1, y1 - r, x1, y1,
           x1 - r, y1, x0 + r, y1, x0, y1, x0, y1 - r, x0, y0 + r, x0, y0]
    return c.create_polygon(pts, smooth=True, **kw)


def change_style(ch):
    if ch is None:
        return '—', '#e6e8eb', '#5b6470'
    if ch > 0:
        return f'+{ch:.1f}', '#dff5e1', '#2e7d32'
    if ch < 0:
        return f'{ch:.1f}', '#fde8e8', '#b42318'
    return '0.0', '#e6e8eb', '#5b6470'


# ---------- app ----------
class App:
    def __init__(self, root):
        self.root = root
        self.ui_q = queue.Queue()
        root.title('Queue Monitor')
        root.geometry('1140x680')
        self.stop_evt = threading.Event()
        self.continue_evt = threading.Event()
        self.info = {}      # folder -> {'name','hwnd','slot','state','last','page'}
        self.history = {}   # folder -> [progress values]
        self.raw = []
        self.selected = None
        self.launching = False
        self.scanning = False
        self.check_job = None
        self.row_folders = []

        top = ttk.Frame(root, padding=10); top.pack(fill='x')
        ttk.Label(top, text='Link:').grid(row=0, column=0, sticky='w')
        self.url = tk.StringVar()
        ttk.Entry(top, textvariable=self.url, width=50).grid(row=0, column=1, sticky='we', padx=4)
        ttk.Label(top, text='Name starts with:').grid(row=0, column=2, sticky='w')
        self.prefix = tk.StringVar()
        ttk.Entry(top, textvariable=self.prefix, width=10).grid(row=0, column=3, padx=4)
        ttk.Label(top, text='Delay (s):').grid(row=0, column=4, sticky='w')
        self.delay = tk.StringVar(value='1')
        ttk.Entry(top, textvariable=self.delay, width=5).grid(row=0, column=5, padx=4)
        ttk.Label(top, text='Check every (s):').grid(row=0, column=6, sticky='w')
        self.check_var = tk.StringVar(value=str(DEFAULT_CHECK_SECONDS))
        e = ttk.Entry(top, textvariable=self.check_var, width=5)
        e.grid(row=0, column=7, padx=4)
        e.bind('<Return>', lambda _ev: self.schedule_check())
        top.columnconfigure(1, weight=1)

        opts = ttk.Frame(root, padding=(10, 0)); opts.pack(fill='x')
        self.park_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(opts, text=f'Batch size {BATCH_SIZE}. Park each batch off-screen after Continue',
                        variable=self.park_var).pack(side='left')

        bar = ttk.Frame(root, padding=(10, 6)); bar.pack(fill='x')
        self.btn_launch = ttk.Button(bar, text='Launch Profiles', command=self.on_launch)
        self.btn_launch.pack(side='left')
        self.btn_continue = ttk.Button(bar, text='Continue to next batch', command=self.on_continue, state='disabled')
        self.btn_continue.pack(side='left', padx=4)
        self.btn_stop = ttk.Button(bar, text='Stop', command=self.on_stop, state='disabled')
        self.btn_stop.pack(side='left')
        self.btn_check = ttk.Button(bar, text='Check Now', command=lambda: self.run_check(auto=False))
        self.btn_check.pack(side='left', padx=12)
        ttk.Button(bar, text='Show Selected Chrome', command=self.show_selected).pack(side='left')
        ttk.Button(bar, text='Export CSV', command=self.export).pack(side='left', padx=4)
        ttk.Button(bar, text='View detected text', command=self.inspect).pack(side='left')

        self.title_var = tk.StringVar(value='All queues')
        ttk.Label(root, textvariable=self.title_var, font=FONT_TITLE, padding=(12, 6)).pack(anchor='w')

        table_frame = ttk.Frame(root, padding=(10, 0)); table_frame.pack(fill='both', expand=True)
        self.canvas = tk.Canvas(table_frame, bg='#ffffff', highlightthickness=0, width=CANVAS_W)
        vsb = ttk.Scrollbar(table_frame, orient='vertical', command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=vsb.set)
        self.canvas.pack(side='left', fill='both', expand=True)
        vsb.pack(side='right', fill='y')
        self.canvas.bind('<Button-1>', self.on_click)
        self.canvas.bind('<Double-Button-1>', lambda _ev: self.show_selected())
        self.canvas.bind('<MouseWheel>', lambda ev: self.canvas.yview_scroll(-1 if ev.delta > 0 else 1, 'units'))

        self.status = tk.StringVar(value='Ready. Click Launch Profiles.')
        ttk.Label(root, textvariable=self.status, wraplength=1080).pack(pady=6)
        root.protocol('WM_DELETE_WINDOW', self.on_close)
        self.refresh_tree()
        self.schedule_check()
        self.adopt_open_windows()
        self.root.after(100, self._pump)

    # ----- helpers -----
    def ui(self, fn, *args):
        """Called from worker threads. Tk is not thread-safe, so queue the call for the main thread."""
        self.ui_q.put((fn, args))

    def _pump(self):
        """Runs on the main thread: applies queued UI updates."""
        while True:
            try:
                fn, args = self.ui_q.get_nowait()
            except queue.Empty:
                break
            try:
                fn(*args)
            except Exception as e:
                self.status.set(f'UI error: {e}')
        self.root.after(100, self._pump)

    def set_status(self, text):
        self.status.set(text)

    # ----- launching -----
    def on_launch(self):
        if self.launching:
            return
        url = self.url.get().strip()
        if not url:
            self.set_status('Enter a link first.'); return
        if '://' not in url:
            url = 'https://' + url
        try:
            delay = float(self.delay.get() or 0)
        except ValueError:
            self.set_status('Delay must be a number.'); return
        self.stop_evt.clear(); self.continue_evt.clear()
        self.launching = True
        self.btn_launch.config(state='disabled')
        self.btn_stop.config(state='normal')
        threading.Thread(target=self.launch_worker,
                         args=(url, self.prefix.get().strip(), delay, bool(self.park_var.get())),
                         daemon=True).start()

    def wait_for_new(self, before):
        for _ in range(40):  # up to ~8 s
            time.sleep(0.2)
            fresh = [h for h in chrome_hwnds() if h not in before]
            if fresh:
                return fresh[0]
        return None

    def launch_worker(self, url, prefix, delay, park_each):
        try:
            base = user_data_dir()
            profiles = sorted(load_profiles(base), key=natural_key)
            if prefix:
                profiles = [p for p in profiles if p[1].startswith(prefix)]
            chrome = find_chrome()
            if not chrome:
                self.ui(self.launch_done, "Couldn't find chrome.exe.")
                return

            todo = []
            for folder, name in profiles:
                cur = self.info.get(folder)
                if cur and cur['state'] in ('open', 'parked') and is_alive(cur['hwnd']):
                    continue  # already open from this session
                if is_profile_active(base, folder):
                    self.ui(self.set_status, f'Skipping {name}: already open.')
                    continue
                todo.append((folder, name))

            batches = [todo[i:i + BATCH_SIZE] for i in range(0, len(todo), BATCH_SIZE)]
            for bi, batch in enumerate(batches):
                opened_here = []
                for slot, (folder, name) in enumerate(batch):
                    if self.stop_evt.is_set():
                        break
                    before = set(chrome_hwnds())
                    subprocess.Popen([chrome, f'--profile-directory={folder}', '--new-window', url],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    hw = self.wait_for_new(before)
                    if hw is None:
                        self.ui(self.set_status, f'No window appeared for {name}.')
                    else:
                        place(hw, slot)
                        self.info[folder] = {'name': name, 'hwnd': hw, 'slot': slot,
                                             'state': 'open', 'last': None, 'page': '—'}
                        opened_here.append(folder)
                        self.ui(self.refresh_tree)
                        self.ui(self.set_status, f'Batch {bi + 1}/{len(batches)}: opened {name}.')
                    self.stop_evt.wait(delay)
                if self.stop_evt.is_set():
                    break
                if bi < len(batches) - 1:
                    self.continue_evt.clear()
                    self.ui(self.show_gate, bi + 1, len(batches))
                    while not self.continue_evt.wait(0.5):
                        if self.stop_evt.is_set():
                            break
                    self.ui(self.hide_gate)
                    if self.stop_evt.is_set():
                        break
                    if park_each:
                        for folder in opened_here:
                            info = self.info[folder]
                            if is_alive(info['hwnd']):
                                park(info['hwnd'])
                                info['state'] = 'parked'
                        self.ui(self.refresh_tree)
            msg = 'Stopped.' if self.stop_evt.is_set() else 'All batches launched.'
            self.ui(self.launch_done, msg)
        except Exception as e:
            self.ui(self.launch_done, f'Launch error: {e}')

    def show_gate(self, next_batch, total):
        self.btn_continue.config(state='normal')
        self.set_status(f'Batch {next_batch} of {total} is loaded. Solve any captchas, then press Continue.')

    def hide_gate(self):
        self.btn_continue.config(state='disabled')

    def on_continue(self):
        self.continue_evt.set()

    def on_stop(self):
        self.stop_evt.set(); self.continue_evt.set()
        self.set_status('Stopping...')

    def launch_done(self, msg):
        self.launching = False
        self.btn_launch.config(state='normal')
        self.btn_continue.config(state='disabled')
        self.btn_stop.config(state='disabled')
        self.refresh_tree()
        self.set_status(msg)

    # ----- periodic checks -----
    def schedule_check(self):
        try:
            secs = max(10.0, float(self.check_var.get()))
        except ValueError:
            secs = float(DEFAULT_CHECK_SECONDS)
        if self.check_job:
            self.root.after_cancel(self.check_job)
        self.check_job = self.root.after(int(secs * 1000), self.periodic_tick)

    def periodic_tick(self):
        self.check_job = None
        self.run_check(auto=True)
        self.schedule_check()

    def adopt_open_windows(self):
        """Track Chrome windows that are already open and were not launched by this app."""
        live = set(chrome_hwnds())
        # Drop rows adopted earlier that are no longer Chrome windows (e.g. from before this filter).
        for key in [k for k in self.info if k.startswith('window-') and self.info[k]['hwnd'] not in live]:
            del self.info[key]
        tracked = {v['hwnd'] for v in self.info.values()}
        for hw in live:
            if hw in tracked:
                continue
            self.info[f'window-{hw}'] = {'name': 'Open window', 'hwnd': hw, 'slot': None,
                                         'state': 'open', 'last': None, 'page': '—'}

    def run_check(self, auto=False):
        if self.scanning:
            return
        self.adopt_open_windows()
        wanted = {v['hwnd']: k for k, v in self.info.items() if v['state'] in ('open', 'parked')}
        if not wanted:
            if not auto:
                self.set_status('No profile windows yet. Launch profiles first.')
            return
        self.scanning = True
        self.btn_check.config(state='disabled')
        if not auto:
            self.set_status('Checking...')

        def worker():
            err = None
            try:
                res = scan_hwnds(set(wanted))
            except Exception as e:
                res = {}; err = str(e)
            self.ui(self.apply_check, wanted, res, err)

        threading.Thread(target=worker, daemon=True).start()

    def apply_check(self, wanted, res, err):
        self.scanning = False
        self.btn_check.config(state='normal')
        now = datetime.now()
        shown = now.strftime('%H:%M:%S')
        stamp = now.isoformat(timespec='seconds')
        bodies = []
        for hw, folder in wanted.items():
            info = self.info[folder]
            if not is_alive(hw):
                info['state'] = 'closed'
                continue
            r = res.get(hw) or {'error': err or 'no data'}
            if 'error' in r:
                info['last'] = {'time': shown, 'ids': [], 'pct': None, 'change': None,
                                'timer': 'Read error: ' + r['error'][:60]}
                continue
            title = (r.get('title') or '').split(' - ')[0].strip()
            if title:
                info['page'] = title[:28]
            pct = r['pct']
            hist = self.history.setdefault(folder, [])
            prev = [p for _, p in hist if p is not None]
            change = (pct - prev[-1]) if (pct is not None and prev) else None
            hist.append((time.time(), pct))
            del hist[:-200]
            timer = r['timer']
            if (timer == 'Not found' or timer.startswith('Ambiguous')) and pct is not None:
                est = self.estimate_time_left(folder)
                if est:
                    timer = est
            info['last'] = {'time': shown, 'ids': r['ids'], 'pct': pct,
                            'change': change, 'timer': timer}
            if r.get('ended'):
                info['state'] = 'ended'  # stops periodic checks for this window
                info['last']['timer'] = 'Event ended'
            bodies.append(f"{info['name']}\n{r['body']}")
            # Log only windows that show queue data, not every Chrome window.
            if r['ids'] or pct is not None:
                write_log(stamp, info['name'], folder, r['ids'], pct, r['timer'])
        self.raw = bodies
        self.refresh_tree()
        note = f' Error: {err}' if err else ''
        ended = sum(1 for k in wanted.values() if self.info[k]['state'] == 'ended')
        end_note = f' {ended} event(s) ended; no longer checked.' if ended else ''
        self.set_status(f'Checked {len(wanted)} windows at {shown}.{end_note}{note}')

    def estimate_time_left(self, folder):
        """Estimate time left from how fast progress has moved recently. Returns text, or None."""
        pts = [(t, p) for t, p in self.history.get(folder, []) if p is not None]
        if len(pts) < 2:
            return None
        now = time.time()
        recent = [(t, p) for t, p in pts if now - t <= 1200]  # last 20 minutes
        if len(recent) < 2:
            recent = pts[-2:]
        (t0, p0), (t1, p1) = recent[0], recent[-1]
        hours = (t1 - t0) / 3600.0
        gained = p1 - p0
        if hours <= 0:
            return None
        if gained <= 0:
            return 'Not moving (est)'
        left = (100.0 - p1) / (gained / hours)
        if left > 24:
            return '>24 h (est)'
        h = int(left)
        m = int(round((left - h) * 60))
        if m == 60:
            h, m = h + 1, 0
        return f'~{h} h {m} min (est)' if h else f'~{m} min (est)'

    # ----- table -----
    def table_rows(self):
        rows = []
        for folder, info in self.info.items():
            last = info.get('last') or {}
            rows.append({
                'folder': folder, 'page': info.get('page', '—'),
                'name': info['name'], 'state': info['state'],
                'ids': ', '.join(last.get('ids', [])) or '-',
                'pct': last.get('pct'), 'change': last.get('change'),
                'timer': last.get('timer', '-'), 'checked': last.get('time', '-'),
            })
        # Rank by progress, highest first; windows with no reading go last. Ties keep launch order.
        rows.sort(key=lambda r: -(r['pct'] if r['pct'] is not None else -1))
        for n, r in enumerate(rows, 1):
            r['num'] = n
        return rows

    def refresh_tree(self):
        rows = self.table_rows()
        self.row_folders = [r['folder'] for r in rows]
        self.title_var.set(f'All queues    {len(rows)} windows')
        c = self.canvas
        c.delete('all')
        c.create_rectangle(0, 0, CANVAS_W, HEADER_H, fill='#f5f6f8', outline='')
        for x, label in [(24, '#'), (110, 'Page'), (BAR_X0, 'Progress'), (PILL_X0, 'Change'),
                         (TIME_X, 'Time left'), (CHECK_X, 'Checked')]:
            c.create_text(x, HEADER_H / 2, text=label, anchor='w', fill='#5b6470', font=FONT)
        y = HEADER_H
        for r in rows:
            cy = y + ROW_H / 2
            selected = r['folder'] == self.selected
            c.create_rectangle(0, y, CANVAS_W, y + ROW_H,
                               fill='#d9e6fb' if selected else '#ffffff', outline='#e3e5e8')
            c.create_text(24, cy, text=f"#{r['num']}", anchor='w', fill='#111111', font=FONT_B)
            c.create_text(110, cy - 9, text=r['page'], anchor='w', fill='#111111', font=FONT)
            sub = r['name'] if r['state'] == 'open' else f"{r['name']} · {r['state']}"
            c.create_text(110, cy + 10, text=sub, anchor='w', fill='#8a929c', font=('Segoe UI', 8))
            # live progress bar
            round_rect(c, BAR_X0, cy - BAR_H / 2, BAR_X1, cy + BAR_H / 2, BAR_H / 2,
                       fill='#e3e5e8', outline='')
            if r['pct'] is not None and r['pct'] > 0:
                fw = (BAR_X1 - BAR_X0) * min(100.0, r['pct']) / 100.0
                round_rect(c, BAR_X0, cy - BAR_H / 2, BAR_X0 + max(fw, BAR_H), cy + BAR_H / 2, BAR_H / 2,
                           fill='#2f5bea', outline='')
            pct_text = f"{r['pct']:.1f}%" if r['pct'] is not None else '—'
            c.create_text(PCT_X, cy, text=pct_text, anchor='e', fill='#111111', font=FONT_PCT)
            label, bg, fg = change_style(r['change'])
            round_rect(c, PILL_X0, cy - 13, PILL_X1, cy + 13, 13, fill=bg, outline='')
            c.create_text((PILL_X0 + PILL_X1) / 2, cy, text=label, fill=fg, font=FONT_B)
            c.create_text(TIME_X, cy, text=r['timer'], anchor='w', fill='#111111', font=FONT)
            c.create_text(CHECK_X, cy, text=r['checked'], anchor='w', fill='#5b6470', font=FONT)
            y += ROW_H
        c.config(scrollregion=(0, 0, CANVAS_W, max(y + 10, HEADER_H + 10)))

    def on_click(self, event):
        y = self.canvas.canvasy(event.y)
        idx = int((y - HEADER_H) // ROW_H)
        if 0 <= idx < len(self.row_folders):
            self.selected = self.row_folders[idx]
            self.refresh_tree()

    def show_selected(self):
        if not self.selected or self.selected not in self.info:
            self.set_status('Click a row in the table first.'); return
        info = self.info[self.selected]
        if not is_alive(info['hwnd']):
            self.set_status('That Chrome window is closed.'); return
        if info['state'] == 'parked':
            place(info['hwnd'], info['slot'])
            info['state'] = 'open'
        focus(info['hwnd'])
        self.refresh_tree()
        self.set_status(f"Showing {info['name']}.")

    # ----- other actions -----
    def export(self):
        p = filedialog.asksaveasfilename(defaultextension='.csv', filetypes=[('CSV', '*.csv')])
        if p:
            with open(p, 'w', newline='', encoding='utf-8-sig') as f:
                w = csv.writer(f)
                w.writerow(['num', 'page', 'profile', 'state', 'queue_id', 'progress', 'change', 'time_left', 'checked'])
                for r in self.table_rows():
                    w.writerow([r['num'], r['page'], r['name'], r['state'], r['ids'],
                                '' if r['pct'] is None else f"{r['pct']:.1f}",
                                '' if r['change'] is None else f"{r['change']:+.1f}",
                                r['timer'], r['checked']])

    def inspect(self):
        w = tk.Toplevel(self.root)
        w.title('Accessible page text from the last check (may contain private information)')
        t = tk.Text(w, wrap='word'); t.pack(fill='both', expand=True)
        t.insert('1.0', '\n\n==========\n\n'.join(self.raw)); t.config(state='disabled')

    def on_close(self):
        self.stop_evt.set(); self.continue_evt.set()
        self.root.destroy()


def ensure_dependencies(root):
    """Install pywinauto on first run. Returns False if it could not be installed."""
    try:
        import pywinauto  # noqa: F401
        return True
    except ImportError:
        pass
    messagebox.showinfo('Queue Monitor',
                        'Installing the one required package (pywinauto). '
                        'This takes a minute the first time.', parent=root)
    CREATE_NO_WINDOW = 0x08000000
    result = subprocess.run([sys.executable, '-m', 'pip', 'install', 'pywinauto'],
                            capture_output=True, text=True, creationflags=CREATE_NO_WINDOW)
    if result.returncode != 0:
        messagebox.showerror('Queue Monitor',
                             'Could not install pywinauto:\n\n' + result.stderr[-800:], parent=root)
        return False
    importlib.invalidate_caches()
    return True


if __name__ == '__main__':
    root = tk.Tk()
    root.withdraw()
    if not ensure_dependencies(root):
        sys.exit(1)
    root.deiconify()
    App(root)
    root.mainloop()
