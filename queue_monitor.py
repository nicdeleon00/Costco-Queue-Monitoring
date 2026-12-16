"""
Queue Monitor (Windows only)

- Opens Chrome profiles in batches of 5. After each batch, solve any captchas,
  then press Continue to load the next batch.
- Each profile gets a fixed spot on screen (slot 1-6 in a 3x2 grid).
  When you press Continue, the finished batch is parked off-screen; click the
  profile in the table and press Show to bring it back.
- Every N seconds, checks queue IDs, progress %, and time left, and appends
  each check to queue_log.csv next to this file.
"""
import csv, json, math, os, re, subprocess, threading, time
import ctypes
from ctypes import wintypes
from datetime import datetime
from pathlib import Path
import tkinter as tk
from tkinter import ttk, filedialog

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


def chrome_hwnds():
    found = []

    def cb(hwnd, _):
        if user32.IsWindowVisible(hwnd) and user32.GetWindowTextLengthW(hwnd) > 0:
            buf = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(hwnd, buf, 256)
            if buf.value == "Chrome_WidgetWin_1":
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


def scan_hwnds(wanted):
    """Return {hwnd: {'ids', 'pct', 'timer', 'body'}} for the given Chrome window handles."""
    import comtypes
    from pywinauto import Desktop
    comtypes.CoInitialize()
    out = {}
    try:
        for win in Desktop(backend='uia').windows(class_name='Chrome_WidgetWin_1', visible_only=False):
            if win.handle not in wanted:
                continue
            try:
                bodies = []; progress = []
                for doc in win.descendants(control_type='Document'):
                    parts = [doc.window_text()]
                    for node in doc.descendants():
                        try:
                            if node.element_info.control_type == 'ProgressBar':
                                progress.append(node)
                        except Exception:
                            pass
                        try:
                            s = node.window_text().strip()
                            if s and s not in parts:
                                parts.append(s)
                        except Exception:
                            pass
                    bodies.append('\n'.join(parts))
                body = '\n'.join(bodies)
                ids = list(dict.fromkeys(ID.findall(body)))
                vals = [v for v in (progress_value(n) for n in progress) if v is not None]
                if vals:
                    pct = vals[0]
                else:
                    pcts = list(dict.fromkeys(PCT.findall(body)))
                    pct = float(pcts[0]) if len(pcts) == 1 else None
                out[win.handle] = {'ids': ids, 'pct': pct, 'timer': pick_timer(body), 'body': body}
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
            w.writerow([stamp, name, folder, q, '' if pct is None else f'{pct:.0f}', timer])


# ---------- app ----------
class App:
    def __init__(self, root):
        self.root = root
        root.title('Queue Monitor')
        root.geometry('1120x640')
        self.stop_evt = threading.Event()
        self.continue_evt = threading.Event()
        self.info = {}      # folder -> {'name','hwnd','slot','state','last'}
        self.history = {}   # folder -> [progress values]
        self.raw = []
        self.launching = False
        self.scanning = False
        self.check_job = None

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

        self.tree = ttk.Treeview(root, columns=('profile', 'slot', 'id', 'pct', 'change', 'timer', 'checked', 'state'),
                                 show='headings', selectmode='browse')
        for k, label, w in [('profile', 'Profile', 150), ('slot', 'Spot', 50), ('id', 'Queue ID', 260),
                            ('pct', 'Progress', 80), ('change', 'Change', 70), ('timer', 'Time left', 230),
                            ('checked', 'Checked', 80), ('state', 'Window', 80)]:
            self.tree.heading(k, text=label); self.tree.column(k, width=w)
        self.tree.pack(fill='both', expand=True, padx=10, pady=5)
        self.tree.bind('<Double-1>', lambda _ev: self.show_selected())

        self.status = tk.StringVar(value='Ready. Click Launch Profiles.')
        ttk.Label(root, textvariable=self.status, wraplength=1040).pack(pady=6)
        root.protocol('WM_DELETE_WINDOW', self.on_close)
        self.schedule_check()

    # ----- helpers -----
    def ui(self, fn, *args):
        self.root.after(0, lambda: fn(*args))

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
                                             'state': 'open', 'last': None}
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

    def run_check(self, auto=False):
        if self.scanning:
            return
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
            pct = r['pct']
            prev = [p for p in self.history.get(folder, []) if p is not None]
            change = (pct - prev[-1]) if (pct is not None and prev) else None
            self.history.setdefault(folder, []).append(pct)
            info['last'] = {'time': shown, 'ids': r['ids'], 'pct': pct,
                            'change': change, 'timer': r['timer']}
            bodies.append(f"{info['name']}\n{r['body']}")
            write_log(stamp, info['name'], folder, r['ids'], pct, r['timer'])
        self.raw = bodies
        self.refresh_tree()
        note = f' Error: {err}' if err else ''
        self.set_status(f'Checked {len(wanted)} windows at {shown}.{note}')

    # ----- table + actions -----
    def refresh_tree(self):
        self.tree.delete(*self.tree.get_children())
        for folder, info in self.info.items():
            last = info.get('last') or {}
            ids = ', '.join(last.get('ids', [])) or '-'
            pct = last.get('pct')
            pct_s = f'{pct:.0f}%' if pct is not None else '-'
            ch = last.get('change')
            ch_s = f'{ch:+.0f}' if ch is not None else '-'
            self.tree.insert('', 'end', iid=folder, values=(
                info['name'], info['slot'] + 1, ids, pct_s, ch_s,
                last.get('timer', '-'), last.get('time', '-'), info['state']))

    def show_selected(self):
        sel = self.tree.selection()
        if not sel:
            self.set_status('Click a profile in the table first.'); return
        info = self.info.get(sel[0])
        if not info or not is_alive(info['hwnd']):
            self.set_status('That Chrome window is closed.'); return
        if info['state'] == 'parked':
            place(info['hwnd'], info['slot'])
            info['state'] = 'open'
        focus(info['hwnd'])
        self.refresh_tree()
        self.set_status(f"Showing {info['name']}.")

    def export(self):
        p = filedialog.asksaveasfilename(defaultextension='.csv', filetypes=[('CSV', '*.csv')])
        if p:
            with open(p, 'w', newline='', encoding='utf-8-sig') as f:
                w = csv.writer(f)
                w.writerow(['profile', 'spot', 'queue_id', 'progress', 'change', 'time_left', 'checked', 'window'])
                w.writerows(self.tree.item(i, 'values') for i in self.tree.get_children())

    def inspect(self):
        w = tk.Toplevel(self.root)
        w.title('Accessible page text from the last check (may contain private information)')
        t = tk.Text(w, wrap='word'); t.pack(fill='both', expand=True)
        t.insert('1.0', '\n\n==========\n\n'.join(self.raw)); t.config(state='disabled')

    def on_close(self):
        self.stop_evt.set(); self.continue_evt.set()
        self.root.destroy()


if __name__ == '__main__':
    root = tk.Tk()
    App(root)
    root.mainloop()
