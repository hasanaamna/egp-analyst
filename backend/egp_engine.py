"""VDT EGP Analyst offline engine.

Runs on this computer only (127.0.0.1). It serves the app (EGP_Analyst.html) and does the heavy work on the datalogs:
  - each datalog CSV is converted once into a binary cache (folder .egp_cache next to the datalogs), so later opens
    are fast and nothing has to fit in memory at once;
  - for the files you open it builds, at the full row rate, the whole-run series the screens use: speed and distance
    per 0.1 s (from the ODDO odometer wheels, or from Hall activity when there is no usable odometer), IMU, events
    input, and every Hall channel averaged into distance bins;
  - the Raw data screen asks for full-resolution rows of any time window.
There is no limit on the number of files.

Start:  python backend\\egp_engine.py            (or double-click "Open EGP Analyst.bat")
Needs:  Python 3.8+, numpy, pandas.
"""
import os, re, sys, json, time, struct, threading, webbrowser, math
from concurrent.futures import ProcessPoolExecutor, as_completed
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
import numpy as np
try:
    import prepare                       # clean/fill/merge, odometer count and interpolate, max odometer
except ImportError:
    prepare = None

VERSION = '1.1'
HOST, PORT = '127.0.0.1', int(os.environ.get('EGP_PORT', '8765'))
APP_DIR = os.path.dirname(os.path.abspath(sys.argv[0] if getattr(sys, 'frozen', False) else __file__))
if getattr(sys, 'frozen', False):
    APP_DIR = getattr(sys, '_MEIPASS', APP_DIR)
# source layout: backend/egp_engine.py serves the app from ../frontend
for _d in (APP_DIR, os.path.join(APP_DIR, 'frontend'), os.path.join(APP_DIR, '..', 'frontend')):
    if os.path.exists(os.path.join(_d, 'EGP_Analyst.html')):
        APP_DIR = os.path.abspath(_d); break
CACHE_VERSION = 1
F_DAC = 1
MCU_BIT = lambda m: 2 << m
SENS_PER_MCU = 16
RE_HALL, RE_ODO, RE_WHEEL = re.compile(r'^F(\d+)H(\d+)$', re.I), re.compile(r'^M\d+H\d+$', re.I), re.compile(r'^ODDO(\d+)$', re.I)
RE_FILE = re.compile(r'^(.*?)(\d+)\.csv$', re.I)


# ---------------------------------------------------------------- conversion -----------------------------------------
def header_of(path):
    with open(path, 'r', encoding='utf-8-sig', errors='replace') as f:
        return [c.strip() for c in f.readline().strip().split(',')]


def layout(H):
    U = [h.upper() for h in H]
    sens = sorted(((int(m.group(1)) - 1) * 4 + int(m.group(2)), H[i]) for i, h in enumerate(U) for m in [RE_HALL.match(h)] if m)
    odo = [H[i] for i, h in enumerate(U) if RE_ODO.match(h)]
    wl = [(int(m.group(1)), i) for i, h in enumerate(U) for m in [RE_WHEEL.match(h)] if m]
    wheel = [H[i] for _, i in sorted(wl)]
    need = [r for r in ('SERIALNO', 'FILENAME', 'ROLL', 'PITCH', 'YAW') if r not in U]
    col = lambda name: H[U.index(name)] if name in U else None
    return dict(sensNo=[s[0] for s in sens], sens=[s[1] for s in sens], odo=odo, wheel=wheel, missing=need,
                serial=col('SERIALNO'), file=col('FILENAME'), roll=col('ROLL'), pitch=col('PITCH'), yaw=col('YAW'), vel=col('VELOCITY'))


def cache_dir(path):
    d, name = os.path.split(path)
    return os.path.join(d, '.egp_cache', os.path.splitext(name)[0])


def cache_ok(path):
    try:
        m = json.load(open(os.path.join(cache_dir(path), 'meta.json')))
        st = os.stat(path)
        return m.get('v') == CACHE_VERSION and m['size'] == st.st_size and abs(m['mtime'] - st.st_mtime) < 1, m
    except Exception:
        return False, None


def convert(path):
    """Read one datalog CSV and write its binary cache. Returns the cache meta."""
    import pandas as pd
    H = header_of(path)
    L = layout(H)
    if L['missing'] or not L['sens']:
        raise ValueError(f'{os.path.basename(path)} is not an original EGP datalog (missing {", ".join(L["missing"]) or "Hall columns"})')
    use = [L['serial'], L['file'], L['roll'], L['pitch'], L['yaw']] + ([L['vel']] if L['vel'] else []) + L['sens'] + L['odo'] + L['wheel']
    df = pd.read_csv(path, usecols=use, dtype=np.float64, engine='c', encoding='utf-8-sig')
    n = len(df)
    hall = df[L['sens']].to_numpy(np.float64)
    fl = np.zeros(n, np.uint8)
    roll = df[L['roll']].to_numpy(np.float64)
    fl[np.isnan(roll)] |= F_DAC
    grp = np.minimum(2, (np.array(L['sensNo']) - 1) // SENS_PER_MCU)
    miss = {'DAC': int((fl & F_DAC).astype(bool).sum())}
    for m in range(3):
        cols = np.flatnonzero(grp == m)
        if not len(cols): miss[f'MCU{m + 1}'] = 0; continue
        sub = hall[:, cols]
        bad = np.isnan(sub).any(axis=1) | (np.nan_to_num(sub) == 0).all(axis=1)
        fl[bad] |= MCU_BIT(m)
        miss[f'MCU{m + 1}'] = int(bad.sum())
    hall16 = np.clip(np.nan_to_num(hall, nan=0.0), 0, 65535).astype(np.uint16)
    clipped = int((hall > 65535).sum())
    odo16 = np.clip(np.nan_to_num(df[L['odo']].to_numpy(np.float64), nan=0.0), 0, 65535).astype(np.uint16) if L['odo'] else np.zeros((n, 0), np.uint16)
    wheel = df[L['wheel']].to_numpy(np.float64) if L['wheel'] else np.zeros((n, 0))
    imu = np.stack([roll, df[L['pitch']].to_numpy(np.float64), df[L['yaw']].to_numpy(np.float64),
                    df[L['vel']].to_numpy(np.float64) if L['vel'] else np.full(n, np.nan)], axis=1).astype(np.float32)
    serial = df[L['serial']].to_numpy(np.float64)
    if np.isnan(serial).any(): serial = np.where(np.isnan(serial), np.arange(n), serial)
    fno = df[L['file']].dropna()
    d = cache_dir(path)
    os.makedirs(d, exist_ok=True)
    np.save(os.path.join(d, 'hall.npy'), hall16)
    np.save(os.path.join(d, 'odo.npy'), odo16)
    np.save(os.path.join(d, 'wheel.npy'), wheel)
    np.save(os.path.join(d, 'imu.npy'), imu)
    np.save(os.path.join(d, 'serial.npy'), serial.astype(np.int64))
    np.save(os.path.join(d, 'fl.npy'), fl)
    st = os.stat(path)
    meta = dict(v=CACHE_VERSION, size=st.st_size, mtime=st.st_mtime, n=n, header=H, sensNo=L['sensNo'], sens=L['sens'], odo=L['odo'],
                wheel=L['wheel'], fileNo=int(fno.iloc[0]) if len(fno) else None, miss=miss, clipped=clipped)
    json.dump(meta, open(os.path.join(d, 'meta.json'), 'w'))
    return meta


def load(path, name):
    return np.load(os.path.join(cache_dir(path), name + '.npy'), mmap_mode='r')


# ---------------------------------------------------------------- session --------------------------------------------
class Session:
    def __init__(self):
        self.lock = threading.Lock()
        self.files = []          # [{path, name, meta, row0}]
        self.progress = {'state': 'idle'}
        self.build = None

    def open(self, folder, names):
        paths = [os.path.join(folder, n) for n in names]
        todo = [p for p in paths if not cache_ok(p)[0]]
        self.progress = {'state': 'converting', 'done': 0, 'total': len(todo), 'file': ''}
        errors = []
        if todo:
            workers = max(1, min(len(todo), (os.cpu_count() or 2) - 1))
            if workers == 1:
                for p in todo:
                    self.progress['file'] = os.path.basename(p)
                    try: convert(p)
                    except Exception as e: errors.append(str(e))
                    self.progress['done'] += 1
            else:
                with ProcessPoolExecutor(workers) as ex:
                    fut = {ex.submit(convert, p): p for p in todo}
                    for f in as_completed(fut):
                        self.progress['file'] = os.path.basename(fut[f])
                        try: f.result()
                        except Exception as e: errors.append(str(e))
                        self.progress['done'] += 1
        if errors: self.progress = {'state': 'error', 'error': errors[0]}; raise ValueError(errors[0])
        files, row0, ref = [], 0, None
        for p in paths:
            ok, m = cache_ok(p)
            if ref is None: ref = m
            elif len(m['sens']) != len(ref['sens']):
                raise ValueError(f'{os.path.basename(p)} has {len(m["sens"])} Hall columns; the first file had {len(ref["sens"])}. Open files from one tool at a time.')
            files.append(dict(path=p, name=os.path.basename(p), meta=m, row0=row0))
            row0 += m['n']                       # SerialNo restarts at 0 in every file: global row = rows before + SerialNo
        with self.lock:
            self.files, self.build = files, None
        self.progress = {'state': 'ready'}
        tot = {k: sum(f['meta']['miss'].get(k, 0) for f in files) for k in ('DAC', 'MCU1', 'MCU2', 'MCU3')}
        return dict(files=[dict(name=f['name'], rows=f['meta']['n'], fileNo=f['meta']['fileNo'], miss=f['meta']['miss']) for f in files],
                    rows=row0, header=ref['header'], sensNo=ref['sensNo'], sens=ref['sens'], odo=ref['odo'], wheel=ref['wheel'], tot=tot,
                    clipped=sum(f['meta'].get('clipped', 0) for f in files))

    def g_of(self, f):
        return f['row0'] + np.asarray(load(f['path'], 'serial'), dtype=np.int64) - int(load(f['path'], 'serial')[0])

    # ---- whole-run build at full rate -------------------------------------------------------------------------------
    def make(self, chans, rate, stopAct, vMove, DX):
        files = self.files
        if not files: raise ValueError('No files open')
        BT = 0.1
        rate = int(rate)
        g0 = 0
        gLast = files[-1]['row0'] + files[-1]['meta']['n'] - 1
        blk = lambda G: ((G - g0) * 10) // rate                     # 0.1 s block of a global row (integer maths)
        nb = int(blk(np.int64(gLast))) + 1
        N, nS = len(chans), len(files[0]['meta']['sens'])
        nW = len(files[0]['meta']['wheel'])
        grp = np.minimum(2, (np.array(files[0]['meta']['sensNo']) - 1) // SENS_PER_MCU)
        bits = np.array([MCU_BIT(int(m)) for m in grp], np.uint8)
        cnt = np.zeros(nb); hs = np.zeros(nb); hn = np.zeros(nb)
        gmx = np.full((nb, N), np.nan, np.float32); gmn = np.full((nb, N), np.nan, np.float32)
        rs = np.zeros(nb); rc = np.zeros(nb); ps = np.zeros(nb); ys = np.zeros(nb); yc = np.zeros(nb); pn = np.zeros(nb)
        inc = np.zeros((nb, nW))
        prevW, prevG = None, None
        for f in files:
            G = self.g_of(f); b = blk(G)
            fl = np.asarray(load(f['path'], 'fl')); H = load(f['path'], 'hall'); imu = np.asarray(load(f['path'], 'imu'), np.float64)
            b0 = int(b[0]); b1 = int(b[-1]) + 1; lb_ = b - b0; nl = b1 - b0; sl = slice(b0, b1)
            bc_ = lambda idx, w=None: np.bincount(idx, w, nl)
            cnt[sl] += bc_(lb_)
            starts = np.r_[0, np.flatnonzero(np.diff(b)) + 1]; ub = b[starts]
            V = np.asarray(H[:, chans], np.float32)
            V[(fl[:, None] & bits[chans][None, :]) != 0] = np.nan
            mx = np.fmax.reduceat(V, starts, axis=0); mn = np.fmin.reduceat(V, starts, axis=0)
            gmx[ub] = np.fmax(gmx[ub], mx); gmn[ub] = np.fmin(gmn[ub], mn)
            v0 = V[:, 0]; ok0 = ~np.isnan(v0)
            hs[sl] += bc_(lb_[ok0], v0[ok0]); hn[sl] += bc_(lb_[ok0])
            r, p_, y = imu[:, 0], imu[:, 1], imu[:, 2]
            ok = ((fl & F_DAC) == 0) & ~np.isnan(r)
            rr, yy = np.radians(r[ok]), np.radians(y[ok]); bo = lb_[ok]
            rs[sl] += bc_(bo, np.sin(rr)); rc[sl] += bc_(bo, np.cos(rr))
            ps[sl] += bc_(bo, p_[ok]); ys[sl] += bc_(bo, np.sin(yy)); yc[sl] += bc_(bo, np.cos(yy)); pn[sl] += bc_(bo)
            if nW:
                W = np.asarray(load(f['path'], 'wheel'), np.float64)
                Wp = np.empty_like(W); Wp[1:] = W[:-1]; Wp[0] = prevW if prevW is not None else np.nan
                Gp = np.r_[prevG if prevG is not None else -10, G[:-1]]
                d = W - Wp
                good = (G - Gp == 1)[:, None] & (d > 0) & (d < 60)
                d = np.where(good, d, 0) / 1000
                for k in range(nW): inc[sl, k] += bc_(lb_, d[:, k])
                prevW, prevG = W[-1], G[-1]
        with np.errstate(invalid='ignore', divide='ignore'):
            rng = gmx - gmn
            act = np.where((~np.isnan(rng)).any(axis=1), np.nanmean(np.where(np.isnan(rng), np.nan, rng), axis=1), np.nan)
            HALL = np.where(hn > 0, hs / np.maximum(hn, 1), np.nan)
        T = np.arange(nb) * BT
        lossB = cnt == 0
        VO = np.where(lossB, vMove, np.where(act < stopAct, 0.0, vMove))
        RT = np.zeros(nb); PT = np.zeros(nb); YT = np.zeros(nb)
        lr = lp = ly = 0.0
        hasI = pn > 0
        rT = np.degrees(np.arctan2(rs, rc)); pT = np.where(hasI, ps / np.maximum(pn, 1), 0); yT = np.degrees(np.arctan2(ys, yc))
        for i in range(nb):
            if hasI[i]: lr, lp, ly = rT[i], pT[i], yT[i]
            RT[i], PT[i], YT[i] = lr, lp, ly
            if lossB[i]: HALL[i] = HALL[i - 1] if i else np.nan
        XT = np.zeros(nb); ODO = []
        odoDist = bool(nW and inc.sum() > 0.5)
        if odoDist:
            for k in range(nW): ODO.append(np.r_[0, np.cumsum(inc[:-1, k])])
            XT = np.r_[0, np.cumsum(inc[:-1].max(axis=1))]
            a = np.maximum(0, np.arange(nb) - 5); z = np.minimum(nb - 1, np.arange(nb) + 5)
            VO = np.where(z > a, (XT[z] - XT[a]) / np.maximum(z - a, 1) / BT, 0.0); VO[VO < 0.01] = 0
        else:
            st = (VO == 0).astype(int)
            s5 = np.convolve(st, np.ones(5, int), 'same')
            VO2 = VO.copy(); mid = np.arange(2, nb - 2)
            VO2[mid] = np.where(lossB[mid], vMove, np.where(s5[mid] >= 3, 0.0, vMove)); VO = VO2
            XT = np.r_[0, np.cumsum(VO[:-1] * BT)]
        # rows -> distance; bins for every Hall channel and the IMU
        def xr_of(G):
            TR = (G - g0) / rate; b = np.minimum(nb - 1, blk(G))
            return TR, b, XT[b] + (TR - T[b]) * VO[b]
        LEN = max(DX * 4, float(xr_of(np.array([gLast]))[2][0]))
        NX = int(math.floor(LEN / DX)) + 1
        RS = np.zeros((nS, NX)); RN = np.zeros((3, NX))
        bs = np.zeros(NX); bc = np.zeros(NX); bp = np.zeros(NX); bys = np.zeros(NX); byc = np.zeros(NX); bn = np.zeros(NX)
        ftab = []
        for f in files:
            G = self.g_of(f); TR, b, XR = xr_of(G)
            xi = np.minimum(NX - 1, np.floor(XR / DX + 0.5).astype(np.int64))
            fl = np.asarray(load(f['path'], 'fl')); H = load(f['path'], 'hall'); imu = np.asarray(load(f['path'], 'imu'), np.float64)
            x0_ = int(xi.min()); x1_ = int(xi.max()) + 1; xs_ = slice(x0_, x1_); nl = x1_ - x0_; xi = xi - x0_   # only the bins this file reaches
            bcx = lambda idx, w=None: np.bincount(idx, w, nl)
            for m in range(3):
                cols = np.flatnonzero(grp == m)
                if not len(cols): continue
                ok = (fl & MCU_BIT(m)) == 0; xo = xi[ok]
                RN[m, xs_] += bcx(xo)
                Hm = np.asarray(H[:, cols], np.float64)[ok]
                for j, c in enumerate(cols): RS[c, xs_] += bcx(xo, Hm[:, j])
            ok = ((fl & F_DAC) == 0) & ~np.isnan(imu[:, 0]); xo = xi[ok]
            r, y = np.radians(imu[ok, 0]), np.radians(imu[ok, 2])
            bs[xs_] += bcx(xo, np.sin(r)); bc[xs_] += bcx(xo, np.cos(r)); bp[xs_] += bcx(xo, imu[ok, 1])
            bys[xs_] += bcx(xo, np.sin(y)); byc[xs_] += bcx(xo, np.cos(y)); bn[xs_] += bcx(xo)
            m = f['meta']; st = []
            if m['miss'].get('DAC'): st.append(['warn', f"{m['miss']['DAC']:,} rows without DAC (IMU)", 'kept, flagged'])
            for k in ('MCU1', 'MCU2', 'MCU3'):
                if m['miss'].get(k): st.append(['bad', f"{m['miss'][k]:,} rows without {k}", 'kept, sensors blank, flagged'])
            ftab.append(dict(name=f['name'], t0=float(TR[0]), t1=float(TR[-1]), exp=m['n'], found=m['n'], st=st, x0=float(XR[0]), x1=float(XR[-1]), fileNo=m['fileNo']))
        with np.errstate(invalid='ignore', divide='ignore'):
            RAWR = (RS / RN[grp]).astype(np.float32)
        RAWR[np.broadcast_to(RN[grp] == 0, RAWR.shape)] = np.nan
        ROLLX = np.zeros(NX, np.float32); PITCHX = np.zeros(NX, np.float32); YAWX = np.zeros(NX, np.float32)
        rX = np.degrees(np.arctan2(bs, bc)); pX = np.where(bn > 0, bp / np.maximum(bn, 1), 0); yX = np.degrees(np.arctan2(bys, byc))
        r0 = p0 = y0 = 0.0; yUn = 0.0; yPrev = None
        for i in range(NX):
            if bn[i]: r0, p0, y0 = rX[i], pX[i], yX[i]
            yUn = yUn + ((y0 - yPrev) % 360 + 540) % 360 - 180 if yPrev is not None else y0
            yPrev = y0
            ROLLX[i], PITCHX[i], YAWX[i] = r0, p0, yUn
        lossRuns, s = [], -1
        for i in range(nb + 1):
            l = i < nb and lossB[i]
            if l and s < 0: s = i
            elif not l and s >= 0: lossRuns.append([s, i - 1, 'No rows between loaded files; not inspected']); s = -1
        out = dict(VO=VO, XT=XT, HALL=HALL, RT=RT, PT=PT, YT=YT, lossB=lossB.astype(np.uint8), RAWR=RAWR.reshape(-1), ROLLX=ROLLX, PITCHX=PITCHX, YAWX=YAWX)
        for k, a in enumerate(ODO): out[f'ODO{k}'] = a
        meta = dict(nb=nb, NX=NX, LEN=LEN, nW=nW if odoDist else 0, odoDist=odoDist, files=ftab, lossRuns=lossRuns, g0=int(g0), gLast=int(gLast),
                    stoppedS=float(((VO == 0) & ~lossB).sum() * BT), rate=rate)
        with self.lock:
            self.build = dict(nb=nb, XT=XT, VO=VO, T=T, rate=rate, g0=g0)
        return meta, out

    # ---- full-resolution rows of a time window ----------------------------------------------------------------------
    def rows(self, t0, t1, maxRows):
        files = self.files
        rate = self.build['rate'] if self.build else 1500
        ga, gz = int(math.floor(max(0, t0) * rate)), int(math.ceil(t1 * rate))
        parts = []
        for f in files:
            a0, n = f['row0'], f['meta']['n']
            if a0 + n <= ga or a0 > gz: continue
            i0, i1 = max(0, ga - a0), min(n, gz - a0 + 1)
            parts.append((f, i0, i1))
        total = sum(i1 - i0 for _, i0, i1 in parts)
        step = max(1, int(math.ceil(total / maxRows))) if maxRows else 1
        cols = {k: [] for k in ('G', 'FN', 'CT', 'S', 'R', 'P', 'Y', 'V', 'FL')}
        for f, i0, i1 in parts:
            sl = slice(i0, i1, step)
            ser = np.asarray(load(f['path'], 'serial')[sl], np.int64)
            cols['G'].append(f['row0'] + ser - int(load(f['path'], 'serial')[0]))
            cols['FN'].append(np.full(len(ser), f['meta']['fileNo'] or 0, np.uint16)); cols['CT'].append(ser.astype(np.uint32))
            cols['S'].append(np.asarray(load(f['path'], 'hall')[sl]))
            imu = np.asarray(load(f['path'], 'imu')[sl])
            for j, k in enumerate('RPYV'): cols[k].append(imu[:, j].astype(np.float32))
            cols['FL'].append(np.asarray(load(f['path'], 'fl')[sl]))
        out = {k: (np.concatenate(v) if v else np.zeros(0)) for k, v in cols.items()}
        out['G'] = out['G'].astype(np.float64); out['S'] = out['S'].reshape(-1).astype(np.uint16)
        return dict(n=int(len(out['G'])), step=step), out


S = Session()


class PrepJob:
    """One data-preparation job at a time (prepare.py), run in a background thread; the app polls it."""
    def __init__(self):
        self.lock = threading.Lock(); self.cancel = False
        self.state, self.step, self.done, self.total, self.lines, self.run, self.error, self.t0 = 'idle', 0, 0, 0, [], '', '', 0

    def log(self, msg):
        with self.lock:
            self.lines.append(f'{time.strftime("%H:%M:%S")}  {msg}')
            if len(self.lines) > 6000: del self.lines[:1000]; self.base = getattr(self, 'base', 0) + 1000

    def status(self, since):
        with self.lock:
            base = getattr(self, 'base', 0)
            return dict(state=self.state, step=self.step, done=self.done, total=self.total, run=self.run, error=self.error,
                        seconds=round(time.time() - self.t0, 1) if self.t0 else 0, next=base + len(self.lines), lines=self.lines[max(0, since - base):])

    def start(self, run, steps, oddo, workers, edge_step=1, keep=False, skip=False):
        if prepare is None: raise ValueError('prepare.py is missing next to egp_engine.py')
        with self.lock:
            if self.state == 'running': raise ValueError('A preparation job is already running')
            self.state, self.step, self.done, self.total, self.lines, self.run, self.error, self.cancel, self.t0 = 'running', 0, 0, 0, [], run, '', False, time.time()
            self.base = 0
        def work():
            try:
                def hook(s):
                    with self.lock: self.step, self.done, self.total = s, 0, 0
                def prog(d, t):
                    with self.lock: self.done, self.total = d, t
                if steps: prepare.run_steps(run, steps, oddo, workers, self.log, prog, lambda: self.cancel, hook, edge_step)
                else: prepare.run_pipeline(run, oddo, edge_step, workers, keep, skip, self.log, prog, lambda: self.cancel, hook)
                with self.lock: self.state = 'done'
            except prepare.Cancelled:
                self.log('Stopped'); 
                with self.lock: self.state = 'cancelled'
            except Exception as e:
                import traceback; traceback.print_exc()
                self.log('Error: ' + str(e))
                with self.lock: self.state, self.error = 'error', str(e)
        threading.Thread(target=work, daemon=True).start()


JOB = PrepJob()


def pack(meta, arrays):
    """Binary reply: 4-byte header length, JSON header, then 8-byte aligned arrays."""
    specs, blobs, off = {}, [], 0
    for k, a in arrays.items():
        a = np.ascontiguousarray(a)
        b = a.tobytes()
        specs[k] = [a.dtype.str.lstrip('<|='), off, int(a.size)]
        pad = (-len(b)) % 8
        blobs.append(b + b'\0' * pad); off += len(b) + pad
    hdr = json.dumps(dict(meta=meta, arrays=specs)).encode()
    hdr += b' ' * ((-(len(hdr) + 4)) % 8)
    return struct.pack('<I', len(hdr)) + hdr + b''.join(blobs)


def pick_folder():
    try:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk(); root.withdraw(); root.attributes('-topmost', True)
        p = filedialog.askdirectory(title='Pick the folder with the EGP datalog CSV files')
        root.destroy()
        return p or ''
    except Exception as e:
        raise ValueError('Could not open the folder dialog: ' + str(e))


def list_folder(folder):
    if not os.path.isdir(folder): raise ValueError('Folder not found: ' + folder)
    out = []
    for name in os.listdir(folder):
        m = RE_FILE.match(name)
        if not m: continue
        p = os.path.join(folder, name)
        try: H = header_of(p)
        except Exception: continue
        L = layout(H)
        if L['missing'] or not L['sens']: continue
        out.append(dict(name=name, no=int(m.group(2)), size=os.path.getsize(p), cached=cache_ok(p)[0]))
    out.sort(key=lambda f: (f['no'], f['name']))
    return out


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **k):
        super().__init__(*a, directory=APP_DIR, **k)

    def log_message(self, *a):
        pass

    def reply(self, code, body, ctype='application/json'):
        if isinstance(body, (dict, list)): body = json.dumps(body).encode()
        self.send_response(code); self.send_header('Content-Type', ctype); self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store'); self.end_headers(); self.wfile.write(body)

    def body(self):
        n = int(self.headers.get('Content-Length') or 0)
        return json.loads(self.rfile.read(n) or b'{}')

    def do_GET(self):
        u = urlparse(self.path); q = {k: v[0] for k, v in parse_qs(u.query).items()}
        try:
            if u.path == '/api/ping': return self.reply(200, dict(ok=True, version=VERSION))
            if u.path == '/api/progress': return self.reply(200, S.progress)
            if u.path == '/api/prep/scan':
                if prepare is None: raise ValueError('prepare.py is missing next to egp_engine.py')
                return self.reply(200, prepare.scan(q['folder']))
            if u.path == '/api/prep/status': return self.reply(200, JOB.status(int(q.get('since', 0))))
            if u.path == '/api/list': return self.reply(200, dict(folder=q['folder'], files=list_folder(q['folder'])))
            if u.path == '/api/rows':
                meta, arr = S.rows(float(q['t0']), float(q['t1']), int(q.get('max', 600000)))
                return self.reply(200, pack(meta, arr), 'application/octet-stream')
        except Exception as e:
            return self.reply(400, dict(error=str(e)))
        if u.path in ('/', ''): self.path = '/EGP_Analyst.html'
        return super().do_GET()

    def do_POST(self):
        u = urlparse(self.path)
        try:
            b = self.body()
            if u.path == '/api/pick': return self.reply(200, dict(folder=pick_folder()))
            if u.path == '/api/prep/start':
                JOB.start(b['run'], [int(s) for s in b.get('steps') or []], b.get('oddo') or [], int(b.get('workers') or 0) or None, int(b.get('edge_step') or 1), bool(b.get('keep')), bool(b.get('skip')))
                return self.reply(200, JOB.status(0))
            if u.path == '/api/prep/cancel':
                JOB.cancel = True; return self.reply(200, JOB.status(0))
            if u.path == '/api/open': return self.reply(200, S.open(b['folder'], b['files']))
            if u.path == '/api/build':
                meta, arr = S.make([int(c) for c in b['chans']], b.get('rate', 1500), float(b.get('stopAct', 25)), float(b.get('vMove', 0.5)), float(b.get('DX', 0.05)))
                return self.reply(200, pack(meta, arr), 'application/octet-stream')
        except Exception as e:
            import traceback; traceback.print_exc()
            return self.reply(400, dict(error=str(e)))
        self.reply(404, dict(error='not found'))


def main():
    try:
        srv = ThreadingHTTPServer((HOST, PORT), Handler)
    except OSError:
        print(f'EGP Analyst is already running on port {PORT}.')
        open_window(); return
    print(f'EGP Analyst engine {VERSION} on http://{HOST}:{PORT}  (close this window to stop)')
    if '--no-window' not in sys.argv: threading.Timer(0.8, open_window).start()
    srv.serve_forever()


def open_window():
    """Open the app in its own window (Edge or Chrome app mode), else the default browser."""
    url = f'http://{HOST}:{PORT}/EGP_Analyst.html'
    import shutil, subprocess
    cands = [os.path.expandvars(p) for p in (r'%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe', r'%ProgramFiles%\Microsoft\Edge\Application\msedge.exe',
                                              r'%ProgramFiles%\Google\Chrome\Application\chrome.exe', r'%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe',
                                              r'%LocalAppData%\Google\Chrome\Application\chrome.exe')] + [shutil.which(x) or '' for x in ('msedge', 'google-chrome', 'chromium')]
    for c in cands:
        if c and os.path.exists(c):
            try: subprocess.Popen([c, f'--app={url}', '--window-size=1500,950']); return
            except Exception: pass
    webbrowser.open(url)


if __name__ == '__main__':
    import multiprocessing; multiprocessing.freeze_support()
    main()
