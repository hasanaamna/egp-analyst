"""VDT EGP Analyst: data preparation, offline (numpy and pandas only).

The three steps of the VDT Unpacker scripts, with the same logic, built into the engine:

  1. Clean, fill and merge   polars_full_processing_*.py
       <run>\\DAC_MAIN_MCU, <run>\\<flapper MCU folders>, <run>\\ODO_MCU   (DataLogs-N.txt in each)
       -> <run>\\Upload_Data\\DataLogs-N.csv
       Every MCU file is cleaned (stray characters removed, rows with the wrong number of columns dropped,
       repeated SerialNo dropped), the MCU files are merged on SerialNo, and every SerialNo from the first to the
       last is present (missing rows are filled from the row before, else the row after).
  2. Odometer count and interpolate   new_oddo_*.py
       Upload_Data -> Upload_Data1: for each chosen ODDOk the pulses of MkH1 are counted (min-max scaled to 0..100,
       rising edge through 85, every second edge counts), the count carries over from file to file, then each pair
       of neighbouring files is interpolated together and ODDOk = count x 61.25 mm. The scripts count every second
       rising edge; the finished datalogs 54 to 61 count every edge, so the number of edges per count is a setting.
  3. Maximum odometer   oddo_max.py
       Upload_Data1 -> Upload_Data1\\new: column max_oddo = running distance from the largest step of the chosen
       ODDOs, taken every 100 rows and interpolated between.

Command line:  python prepare.py <run folder> [--steps 1,2,3] [--oddo ODDO1,ODDO2,ODDO3,ODDO4] [--workers 4]
"""
import os, re, io, sys, time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
import warnings
import numpy as np
import pandas as pd
warnings.filterwarnings('ignore', category=pd.errors.PerformanceWarning)

SCALE_FACTOR = 61.25
THRESHOLD = 85
COUNTER = 100
EDGE_STEP = 1                 # rising edges per odometer count: 1 reproduces the finished datalogs 54 to 61; the unpacker scripts use 2
ODDO_MAP = {f'ODDO{k}': (f'M{k}H1', f'ScaledM{k}H1', f'Oddometer_count_{k}') for k in range(1, 5)}
DAC, ODO = 'DAC_MAIN_MCU', 'ODO_MCU'
DAC_NAMES = {1: 'ROLL', 2: 'PITCH', 3: 'YAW', 4: 'ODDO1', 5: 'ODDO1_SPEED', 6: 'ODDO2', 7: 'ODDO2_SPEED', 8: 'VELOCITY',
             9: 'BATTERY_PERCENTAGE', 10: 'BATTERY_VOLTAGE', 11: 'TEMP1', 12: 'TEMP2', 13: 'Filename'}
ODO_NAMES = {}
for _k in range(1, 5):
    for _h in range(1, 5): ODO_NAMES[(_k - 1) * 5 + _h] = f'M{_k}H{_h}'
    ODO_NAMES[_k * 5] = f'M{_k}P{_k}'
RE_TXT = re.compile(r'^DataLogs-(\d+)\.txt$', re.I)
RE_CSV = re.compile(r'^DataLogs-(\d+)\.csv$', re.I)


class Cancelled(Exception):
    pass


def natural(s):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r'(\d+)', s)]


def numbered(folder, rx):
    out = []
    if os.path.isdir(folder):
        for n in os.listdir(folder):
            m = rx.match(n)
            if m: out.append((int(m.group(1)), n))
    return sorted(out)


def flapper_folders(run):
    names = [n for n in os.listdir(run) if os.path.isdir(os.path.join(run, n)) and n not in (DAC, ODO) and not n.startswith('Upload_Data')]
    named = [n for n in names if 'flapper' in n.lower()]
    return sorted(named or names, key=natural)


def scan(run):
    """What is in a run folder: raw MCU folders and the three output folders."""
    if not os.path.isdir(run): raise ValueError('Folder not found: ' + run)
    ff = flapper_folders(run)
    raw = [dict(name=DAC, files=len(numbered(os.path.join(run, DAC), RE_TXT)), ok=os.path.isdir(os.path.join(run, DAC)))]
    raw += [dict(name=n, files=len(numbered(os.path.join(run, n), RE_TXT)), ok=True) for n in ff]
    raw.append(dict(name=ODO, files=len(numbered(os.path.join(run, ODO), RE_TXT)), ok=os.path.isdir(os.path.join(run, ODO))))
    outs = []
    for label, sub in (('Upload_Data', 'Upload_Data'), ('Upload_Data1', 'Upload_Data1'), ('Upload_Data1\\new', os.path.join('Upload_Data1', 'new'))):
        p = os.path.join(run, sub)
        files = numbered(p, RE_CSV)
        outs.append(dict(name=label, path=p, files=len(files), first=files[0][0] if files else None, last=files[-1][0] if files else None))
    return dict(run=run, raw=raw, flappers=len(ff), out=outs)


# ------------------------------------------------------------------------------------------------ step 1
def detect_data_columns(path, sample=5000):
    counts = Counter()
    with open(path, 'r', encoding='utf-8', errors='replace') as f:
        for i, line in enumerate(f):
            line = line.replace('\x00', '').strip()
            if line: counts[line.count(',') + 1] += 1
            if i >= sample: break
    return counts.most_common(1)[0][0] - 1 if counts else 0


def flapper_names(n_cols, first_flapper):
    """Column names of one flapper MCU file: 5 columns per flapper, F<g>H1..H4 then F<g>P<((g-1) mod 4)+1>."""
    names, col, g = {}, 1, first_flapper
    for _ in range(n_cols // 5):
        for h in range(1, 5):
            names[col] = f'F{g}H{h}'; col += 1
        names[col] = f'F{g}P{(g - 1) % 4 + 1}'; col += 1; g += 1
    return names, g


def read_mcu(path, names, st, is_dac, serial_only=False):
    with open(path, 'r', encoding='utf-8', errors='replace') as f:
        lines = [l.replace('\x00', '') for l in f]
    if len(lines) <= 1: return None
    if lines[0].count(',') < lines[1].count(','): lines = lines[1:]          # a header line is shorter than the data
    body = [l.strip() for l in lines]; body = [l for l in body if l]
    if not body: return None
    cnt = Counter(l.count(',') + 1 for l in body)
    ncol = cnt.most_common(1)[0][0]
    good = [l for l in body if l.count(',') + 1 == ncol]
    if not good or ncol < 2: return None
    text = '\n'.join(good).replace('#', '').replace('\\', '')
    if serial_only:                                                           # only the SerialNo column (for the row range)
        s = pd.read_csv(io.StringIO(text), header=None, usecols=[0], dtype=str, engine='c')[0]
        s = pd.to_numeric(s.str.replace(r'[^\d]', '', regex=True), errors='coerce').dropna().astype(np.int64)
        return pd.DataFrame({'SerialNo': s.drop_duplicates().to_numpy()})
    cols = ['SerialNo'] + [names.get(i, f'column_{i}') for i in range(1, ncol)]
    try:
        df = pd.read_csv(io.StringIO(text), header=None, names=cols, dtype=dict({'SerialNo': str}, **{c: np.float64 for c in cols[1:]}), engine='c', float_precision='round_trip')
    except (ValueError, TypeError):                                           # stray text in a value: coerce cell by cell
        df = pd.read_csv(io.StringIO(text), header=None, names=cols, dtype=str, engine='c')
        for c in cols[1:]: df[c] = pd.to_numeric(df[c].str.strip(), errors='coerce')
    df['SerialNo'] = pd.to_numeric(df['SerialNo'].str.replace(r'[^\d]', '', regex=True), errors='coerce')
    df = df[df['SerialNo'].notna()]
    df['SerialNo'] = df['SerialNo'].astype(np.int64)
    if is_dac: df['Filename'] = st
    return df.drop_duplicates(subset='SerialNo', keep='first')


def merge_frames(dfs):
    m = dfs[0]
    for d in dfs[1:]:
        m = m.merge(d, on='SerialNo', how='outer', suffixes=('', '_dup'))
        for c in [c for c in m.columns if c.endswith('_dup')]:
            b = c[:-4]
            if b in m.columns: m[b] = m[b].combine_first(m[c])
            else: m = m.rename(columns={c: b})
        m = m[[c for c in m.columns if not c.endswith('_dup')]]
    return m


def merge_run_file(run, st, light=False):
    """Step 1 in memory. light=True: only the ODO_MCU columns and the SerialNo range of the others (enough for counting)."""
    ff = flapper_folders(run)
    folders = [DAC] + ff + [ODO]
    first, dfs, msgs = 1, [], []
    for i, folder in enumerate(folders):
        path = os.path.join(run, folder, f'DataLogs-{st}.txt')
        if i == 0: names = DAC_NAMES
        elif folder == ODO: names = ODO_NAMES
        else:
            n = detect_data_columns(path) if os.path.exists(path) else 0
            if n < 5: n = 20                                                  # missing or empty file: assume 4 flappers
            names, nxt = flapper_names(n, first); first = nxt
        if not os.path.exists(path): msgs.append(f'{folder}: no DataLogs-{st}.txt'); continue
        df = read_mcu(path, names, st, i == 0, serial_only=light and folder != ODO)
        if df is None: msgs.append(f'{folder}: DataLogs-{st}.txt is empty'); continue
        dfs.append(df)
    if not dfs: return None, msgs + ['nothing to merge']
    m = merge_frames(dfs).sort_values('SerialNo')
    full = pd.DataFrame({'SerialNo': np.arange(int(m['SerialNo'].min()), int(m['SerialNo'].max()) + 1, dtype=np.int64)})
    m = full.merge(m, on='SerialNo', how='left')
    if 'Filename' in m.columns: m['Filename'] = m['Filename'].ffill().bfill().astype(np.int64)
    miss = int(m.drop(columns='SerialNo').isna().any(axis=1).sum())
    rest = [c for c in m.columns if c != 'SerialNo']
    m[rest] = m[rest].ffill().bfill()
    if miss: msgs.append(f'{miss} rows had missing values: filled from the neighbouring rows')
    return m, msgs


def clean_fill_merge_file(args):
    run, st, out_dir = args
    m, msgs = merge_run_file(run, st)
    if m is None: return st, 0, 0, msgs
    m.to_csv(os.path.join(out_dir, f'DataLogs-{st}.csv'), index=False)
    return st, len(m), m.shape[1], msgs


# ------------------------------------------------------------------------------------------------ step 2
def count_events(x, edge_step=EDGE_STEP):
    """MinMaxScaler to 0..1, x100 rounded, rising edge through THRESHOLD, every `edge_step`-th edge counts. Returns (scaled, event rows)."""
    x = np.asarray(x, np.float64)
    with np.errstate(invalid='ignore'):
        mn, mx = np.nanmin(x), np.nanmax(x)
        rng = mx - mn
        scale = 1.0 / rng if rng != 0 else 1.0
        scaled = np.round((x * scale + (0.0 - mn * scale)) * 100)
        above = scaled > THRESHOLD
    ev = (np.flatnonzero(above[1:] & ~above[:-1]) + 1)[::max(1, int(edge_step))]
    return scaled, ev


def interpolate_pair(a, b, first):
    """Both files together: values that occur more than once are dropped, the very first value of the run is 0,
    then linear interpolation (ends take the nearest value)."""
    c = np.concatenate([a, b]).astype(np.float64)
    ok = ~np.isnan(c)
    if ok.any():
        v = c[ok]
        _, inv, cnt = np.unique(v, return_inverse=True, return_counts=True)
        v[cnt[inv.reshape(-1)] > 1] = np.nan
        c[ok] = v
    if first: c[0] = 0.0
    ok = ~np.isnan(c)
    if not ok.any(): return c
    x = np.arange(len(c))
    return np.interp(x, x[ok], c[ok])


def odometer_fill_interpolate(run, oddo_list, log, progress, cancelled, edge_step=EDGE_STEP):
    src, dst = os.path.join(run, 'Upload_Data'), os.path.join(run, 'Upload_Data1')
    files = numbered(src, RE_CSV)
    if not files: raise ValueError('Upload_Data has no DataLogs-N.csv files: run step 1 first')
    os.makedirs(dst, exist_ok=True)
    count = {o: 0 for o in oddo_list}
    prev = None                                             # (file name, DataFrame, {oddo: interpolated count of that file})
    start = files[0][0]

    def flush(p, done):
        name, df, cols = p
        for o in oddo_list:
            sc, cn = ODDO_MAP[o][1], ODDO_MAP[o][2]
            df[cn] = cols[o]
            df[o] = cols[o] * SCALE_FACTOR
        df.to_csv(os.path.join(dst, name), index=False)
        progress(done, len(files))

    for k, (no, name) in enumerate(files):
        if cancelled(): raise Cancelled()
        df = pd.read_csv(os.path.join(src, name)).copy()
        raw = {}
        for o in oddo_list:
            sensor, sc, cn = ODDO_MAP[o]
            if sensor not in df.columns: raise ValueError(f'{name}: column {sensor} not found')
            scaled, ev = count_events(df[sensor].to_numpy(), edge_step)
            cnt = np.full(len(df), np.nan)
            cnt[ev] = count[o] + 1 + np.arange(len(ev))
            count[o] += len(ev)
            df[sc] = scaled
            df[cn] = np.nan                                  # keeps the column order of the original: Scaled, count per ODDO
            raw[o] = cnt
        if prev is None:
            prev = (name, df, raw)
            continue
        pname, pdf, pcols = prev
        n = len(pdf)
        new_prev_cols = {}
        for o in oddo_list:
            c = interpolate_pair(pcols[o], raw[o], first=(k == 1))
            pcols[o] = c[:n]; new_prev_cols[o] = c[n:]
        flush((pname, pdf, pcols), k)
        log(f'{pname}: counted and interpolated together with {name}; counts so far {dict(count)}')
        prev = (name, df, new_prev_cols)
    flush(prev, len(files))
    log(f'{prev[0]}: written (last file)')
    return dst


# ------------------------------------------------------------------------------------------------ step 3
def max_oddo_values(O, counter=COUNTER):
    """O: rows x chosen ODDO columns. Start at the largest value of the first row, add the largest step of any chosen
    ODDO between rows taken every `counter` rows (and the last row), interpolate between."""
    n = len(O)
    idx = np.arange(0, n, counter)
    if idx[-1] != n - 1: idx = np.append(idx, n - 1)
    S = O[idx]
    steps = np.diff(S, axis=0).max(axis=1) if len(idx) > 1 else np.zeros(0)
    vals = np.cumsum(np.concatenate([[S[0].max()], steps]))
    return np.interp(np.arange(n), idx, vals)


def max_oddo_file(args):
    src, dst, oddo_list = args
    df = pd.read_csv(src).copy()
    miss = [o for o in oddo_list if o not in df.columns]
    if miss: raise ValueError(f'{os.path.basename(src)}: no column {", ".join(miss)}')
    df['max_oddo'] = max_oddo_values(df[oddo_list].to_numpy(np.float64))
    df.to_csv(dst, index=False)
    return os.path.basename(src), len(df)


# ------------------------------------------------------------------------------------------------ one pass
def compact(df, odd=()):
    """Smaller CSV: whole-number columns as integers, counts to 8 decimals, ODDO and max_oddo to 0.1 micrometre."""
    A = df.to_numpy(np.float64)
    with np.errstate(invalid='ignore'):
        whole = np.all(A == np.floor(A), axis=0)
    for c, w in zip(df.columns, whole):
        if w and c != 'SerialNo': df[c] = df[c].astype(np.int64)
    for c in df.columns:
        if c.startswith('Oddometer_count_'): df[c] = df[c].round(8)
        elif c == 'max_oddo' or c in ODDO_MAP: df[c] = df[c].round(4)
    return df


def scan_odometer(args):
    """Pass 1 (parallel): the odometer pulse rows of one file, from the ODO_MCU file alone."""
    run, st, oddo_list, edge_step = args
    m, msgs = merge_run_file(run, st, light=True)
    if m is None: raise ValueError(f'DataLogs-{st}: ' + '; '.join(msgs))
    ev = {}
    for o in oddo_list:
        sensor = ODDO_MAP[o][0]
        if sensor not in m.columns: raise ValueError(f'DataLogs-{st}: ODO_MCU file missing or without {sensor}')
        ev[o] = count_events(m[sensor].to_numpy(), edge_step)[1].astype(np.int64)
    return st, len(m), ev


def plan_counts(infos, oddo_list, tmp, log, progress, cancelled):
    """Pass 2 (in order, small arrays only): carry the count over the files and interpolate each pair of neighbours
    together, exactly as step 2 does. The final count of every file goes to <tmp>\\<n>.npy."""
    count = {o: 0 for o in oddo_list}
    prev = None
    def save(st, cols): np.save(os.path.join(tmp, f'{st}.npy'), np.column_stack([cols[o] for o in oddo_list]))
    for k, (st, n, ev) in enumerate(infos):
        if cancelled(): raise Cancelled()
        raw = {}
        for o in oddo_list:
            c = np.full(n, np.nan); c[ev[o]] = count[o] + 1 + np.arange(len(ev[o])); count[o] += len(ev[o]); raw[o] = c
        if prev is None: prev = (st, n, raw); continue
        pst, pn, pcols = prev
        nxt = {}
        for o in oddo_list:
            c = interpolate_pair(pcols[o], raw[o], first=(k == 1))
            pcols[o] = c[:pn]; nxt[o] = c[pn:]
        save(pst, pcols)
        prev = (st, n, nxt)
        progress(k, len(infos))
    save(prev[0], prev[1:][1])
    log(f'{sum(count.values()) // len(oddo_list):,} counts on average per odometer over {len(infos)} files')


def write_final(args):
    """Pass 3 (parallel): merge the file, add Scaled/count/ODDO/max_oddo, write the one output file."""
    run, st, out, oddo_list, edge_step, tmp, keep, skip = args
    dst = os.path.join(out, f'DataLogs-{st}.csv')
    if skip and os.path.exists(dst): return st, -1
    m, msgs = merge_run_file(run, st)
    if m is None: raise ValueError(f'DataLogs-{st}: ' + '; '.join(msgs))
    if keep:
        d0 = os.path.join(run, 'Upload_Data'); os.makedirs(d0, exist_ok=True)
        m.to_csv(os.path.join(d0, f'DataLogs-{st}.csv'), index=False)
    cnt = np.load(os.path.join(tmp, f'{st}.npy'))
    if len(cnt) != len(m): raise ValueError(f'DataLogs-{st}: rows changed between passes ({len(cnt)} vs {len(m)})')
    for j, o in enumerate(oddo_list):
        sensor, sc, cn = ODDO_MAP[o]
        m[sc] = count_events(m[sensor].to_numpy(), edge_step)[0]
        m[cn] = cnt[:, j]
    for j, o in enumerate(oddo_list): m[o] = cnt[:, j] * SCALE_FACTOR
    if keep:
        d1 = os.path.join(run, 'Upload_Data1'); os.makedirs(d1, exist_ok=True)
        compact(m.copy()).to_csv(os.path.join(d1, f'DataLogs-{st}.csv'), index=False)
    m['max_oddo'] = max_oddo_values(m[oddo_list].to_numpy(np.float64))
    compact(m).to_csv(dst + '.tmp', index=False)
    os.replace(dst + '.tmp', dst)
    return st, len(m)


def run_pipeline(run, oddo_list, edge_step=EDGE_STEP, workers=None, keep=False, skip=False, log=print, progress=lambda d, t: None,
                 cancelled=lambda: False, step_hook=lambda s: None):
    """Raw MCU text files -> Upload_Data1\\new\\DataLogs-N.csv in one pass (steps 1, 2 and 3 together), no intermediate copies
    unless keep=True."""
    import shutil
    workers = workers or max(1, min(4, (os.cpu_count() or 2) - 1))
    oddo_list = [o for o in oddo_list if o in ODDO_MAP] or list(ODDO_MAP)
    t0 = time.time()
    nums = [n for n, _ in numbered(os.path.join(run, DAC), RE_TXT)]
    if not nums: raise ValueError(f'No DataLogs-N.txt files in {os.path.join(run, DAC)}')
    out = os.path.join(run, 'Upload_Data1', 'new'); os.makedirs(out, exist_ok=True)
    tmp = os.path.join(run, '_prepare_tmp'); shutil.rmtree(tmp, ignore_errors=True); os.makedirs(tmp)
    log(f'{len(nums)} files, {workers} processes, ODDOs {", ".join(oddo_list)}, every {edge_step} rising edge(s) per count' + ('; also keeping Upload_Data and Upload_Data1' if keep else ''))
    try:
        step_hook(1); log('Pass 1: odometer pulses of every file')
        info = {}
        for st, n, ev in run_pool(scan_odometer, [(run, s, oddo_list, edge_step) for s in nums], workers, log, progress, cancelled, 'scan'):
            info[st] = (st, n, ev)
        infos = [info[s] for s in nums]
        step_hook(2); log('Pass 2: carry the count over the files and interpolate')
        plan_counts(infos, oddo_list, tmp, log, progress, cancelled)
        step_hook(3); log('Pass 3: merge, add the odometer columns, write the datalogs')
        wrote = 0
        for st, n in run_pool(write_final, [(run, s, out, oddo_list, edge_step, tmp, keep, skip) for s in nums], workers, log, progress, cancelled, 'write'):
            if n < 0: log(f'DataLogs-{st}: already written, skipped')
            else: wrote += 1; log(f'DataLogs-{st}: {n:,} rows written')
        log(f'{wrote} files written to {out}')
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    log(f'Done in {time.time() - t0:.0f} s')
    return out


# ------------------------------------------------------------------------------------------------ runner
def run_pool(fn, tasks, workers, log, progress, cancelled, label):
    done = 0
    if workers <= 1:
        for t in tasks:
            if cancelled(): raise Cancelled()
            yield fn(t); done += 1; progress(done, len(tasks))
        return
    with ProcessPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(fn, t) for t in tasks]
        try:
            for f in as_completed(futs):
                if cancelled():
                    for g in futs: g.cancel()
                    raise Cancelled()
                yield f.result(); done += 1; progress(done, len(tasks))
        finally:
            for g in futs: g.cancel()


def run_steps(run, steps, oddo_list, workers=None, log=print, progress=lambda d, t: None, cancelled=lambda: False, step_hook=lambda s: None, edge_step=EDGE_STEP):
    workers = workers or max(1, min(4, (os.cpu_count() or 2) - 1))
    oddo_list = [o for o in oddo_list if o in ODDO_MAP] or list(ODDO_MAP)
    t0 = time.time()
    if 1 in steps:
        step_hook(1); log('Step 1: clean, fill and merge')
        d = os.path.join(run, DAC)
        nums = [n for n, _ in numbered(d, RE_TXT)]
        if not nums: raise ValueError(f'No DataLogs-N.txt files in {d}')
        out = os.path.join(run, 'Upload_Data'); os.makedirs(out, exist_ok=True)
        ff = flapper_folders(run)
        log(f'{len(nums)} files, DAC_MAIN_MCU + {len(ff)} flapper MCU folders ({", ".join(ff)}) + ODO_MCU, {workers} processes')
        bad = 0
        for st, rows, cols, msgs in run_pool(clean_fill_merge_file, [(run, n, out) for n in nums], workers, log, progress, cancelled, 'merge'):
            log(f'DataLogs-{st}: {rows:,} rows, {cols} columns' + ('; ' + '; '.join(msgs) if msgs else ''))
            bad += 0 if rows else 1
        if bad: log(f'{bad} file(s) could not be merged')
    if 2 in steps:
        step_hook(2); log('Step 2: odometer count and interpolation for ' + ', '.join(oddo_list) + f', every {edge_step}{"st" if edge_step == 1 else "nd" if edge_step == 2 else "th"} rising edge counts')
        odometer_fill_interpolate(run, oddo_list, log, progress, cancelled, edge_step)
    if 3 in steps:
        step_hook(3); log('Step 3: maximum odometer for ' + ', '.join(oddo_list))
        src, dst = os.path.join(run, 'Upload_Data1'), os.path.join(run, 'Upload_Data1', 'new')
        files = numbered(src, RE_CSV)
        if not files: raise ValueError('Upload_Data1 has no DataLogs-N.csv files: run step 2 first')
        os.makedirs(dst, exist_ok=True)
        for name, rows in run_pool(max_oddo_file, [(os.path.join(src, n), os.path.join(dst, n), oddo_list) for _, n in files], workers, log, progress, cancelled, 'max'):
            log(f'{name}: max_oddo added ({rows:,} rows)')
    log(f'Done in {time.time() - t0:.0f} s')


if __name__ == '__main__':
    import argparse, multiprocessing
    multiprocessing.freeze_support()
    ap = argparse.ArgumentParser()
    ap.add_argument('run'); ap.add_argument('--steps', default='all', help='all = one pass (default); or 1,2,3 for the separate steps with their own folders'); ap.add_argument('--keep', action='store_true', help='one pass: also write Upload_Data and Upload_Data1'); ap.add_argument('--skip-existing', action='store_true'); ap.add_argument('--oddo', default=','.join(ODDO_MAP)); ap.add_argument('--workers', type=int, default=0); ap.add_argument('--edge-step', type=int, default=EDGE_STEP, help='1 = every rising edge counts (default, matches datalogs 54-61), 2 = every second (as in the unpacker scripts)')
    a = ap.parse_args()
    if a.steps == 'all': run_pipeline(a.run, a.oddo.split(','), a.edge_step, a.workers or None, a.keep, a.skip_existing)
    else: run_steps(a.run, [int(s) for s in a.steps.split(',')], a.oddo.split(','), a.workers or None, edge_step=a.edge_step)
