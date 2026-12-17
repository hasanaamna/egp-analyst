"""Scan every datalog (original column layout, see layout.py): weld-like events (most arms kick together) and 0.1 s block summaries."""
import sys, os, json, numpy as np, pandas as pd
from multiprocessing import Pool
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from load import CAL, LIVE
from layout import chname, datalog, file_row0, file_numbers, SERIAL

OUT = sys.argv[1] if len(sys.argv) > 1 else 'scan'
B = 150  # rows per 0.1 s block


def one(fno):
    p = datalog(fno)
    use = [SERIAL, 'ROLL', 'PITCH', 'YAW'] + [chname(k) for k in LIVE]
    df = pd.read_csv(p, usecols=use)
    G = file_row0(fno) + df[SERIAL].to_numpy()       # row number in the whole run (SerialNo restarts in every file)
    n = len(df)
    D = np.empty((n, len(LIVE)), dtype=np.float32)
    raw = df[[chname(k) for k in LIVE]].to_numpy(dtype=np.float64)
    valid = ~np.isnan(raw)
    for j, k in enumerate(LIVE):
        c, d = CAL[chname(k)]
        D[:, j] = np.interp(np.nan_to_num(raw[:, j], nan=c[0]), c, d)
    # channel health for this file: share of rows at zero (arm not reading) and erratic toggling (big row-to-row jumps)
    zero = (D < 0.3).mean(axis=0)
    jump = (np.abs(np.diff(D, axis=0)) > 8).mean(axis=0)
    good = (zero < 0.5) & (jump < 0.01)
    base = pd.DataFrame(D).rolling(451, center=True, min_periods=50).median().to_numpy()
    Z = D - base
    up = (Z > 2.0) & valid & good[None, :]
    frac = up.sum(axis=1) / max(1, good.sum())
    fr = pd.Series(frac).rolling(15, center=True, min_periods=1).max().to_numpy()
    med = np.median(D, axis=1)
    # events: frac over 0.5, merged within 0.15 s
    ev = []
    on = np.flatnonzero(fr >= 0.5)
    if len(on):
        starts = [on[0]]; ends = []
        for a, b in zip(on[:-1], on[1:]):
            if b - a > 225: ends.append(a); starts.append(b)
        ends.append(on[-1])
        for s, e in zip(starts, ends):
            pk = s + int(np.argmax(frac[s:e + 1]))
            ev.append({'g': int(G[pk]), 'w': int(e - s + 1), 'frac': round(float(frac[pk]), 3), 'amp': round(float(np.nanmedian(Z[pk])), 2)})
    nb = (n + B - 1) // B
    blk = []
    R, P, Y = df['ROLL'].to_numpy(), df['PITCH'].to_numpy(), df['YAW'].to_numpy()
    for b in range(nb):
        a, z = b * B, min(n, (b + 1) * B)
        Db = D[a:z]
        rg = (Db.max(axis=0) - Db.min(axis=0))[good] if good.any() else np.array([0.0])
        act = float(np.median(rg))
        r = R[a:z]; y = Y[a:z]
        rr = float(np.degrees(np.arctan2(np.nanmean(np.sin(np.radians(r))), np.nanmean(np.cos(np.radians(r)))))) if np.isfinite(r).any() else None
        yy = float(np.degrees(np.arctan2(np.nanmean(np.sin(np.radians(y))), np.nanmean(np.cos(np.radians(y)))))) if np.isfinite(y).any() else None
        pp = float(np.nanmean(P[a:z])) if np.isfinite(P[a:z]).any() else None
        blk.append([int(G[a]), round(act, 2), round(float(np.median(np.median(Db[:, good], axis=1)) if good.any() else np.median(med[a:z])), 2), None if rr is None else round(rr, 2), None if pp is None else round(pp, 2), None if yy is None else round(yy, 2)])
    json.dump({'f': fno, 'n': n, 'g0': int(G[0]), 'ev': ev, 'blk': blk, 'good': [int(x) for x in good], 'zero': [round(float(x), 3) for x in zero], 'jump': [round(float(x), 4) for x in jump]}, open(os.path.join(OUT, f'{fno:03d}.json'), 'w'))
    return fno, n, len(ev)


if __name__ == '__main__':
    os.makedirs(OUT, exist_ok=True)
    files = [int(a) for a in sys.argv[2:]] or file_numbers()
    files = [f for f in files if not os.path.exists(os.path.join(OUT, f'{f:03d}.json'))]
    with Pool(10) as pool:
        for i, (f, n, k) in enumerate(pool.imap_unordered(one, files), 1):
            print(f'{i}/{len(files)} file {f}: {n} rows, {k} events', flush=True)
