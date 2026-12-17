"""Count odometer high peaks per 0.1 s block for every file.
A high peak counts when the wheel signal MkH1 rises above 85% of full scale (65535) after having dropped below 70% (hysteresis).
Each high-to-high peak is 61.25 mm of wheel travel. Output: odoscan/NNN.json with per-block counts per wheel."""
import sys, os, json, numpy as np, pandas as pd
from multiprocessing import Pool
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from layout import datalog, file_row0, file_numbers, odo_col, SERIAL
OUT = 'odoscan'; HI = 0.85 * 65535; LO = 0.70 * 65535; B = 150


def peaks(v):
    v = np.nan_to_num(v, nan=0.0); up = np.zeros(len(v), bool); armed = True
    hi = v >= HI; lo = v < LO
    # vectorised hysteresis: state flips to high at hi, back to armed at lo
    st = np.where(hi, 1, np.where(lo, 0, -1)).astype(np.int8)
    idx = np.flatnonzero(st >= 0)
    if not len(idx): return up
    s = st[idx]; ch = np.flatnonzero((s[1:] == 1) & (s[:-1] == 0)) + 1
    up[idx[ch]] = True
    if s[0] == 1: up[idx[0]] = True
    return up


def one(fno):
    p = datalog(fno)
    df = pd.read_csv(p, usecols=[SERIAL] + [odo_col(k) for k in range(1, 5)])
    n = len(df); nb = (n + B - 1) // B; res = []
    for k in range(1, 5):
        u = peaks(df[odo_col(k)].to_numpy(dtype=float))
        valid = int(df[odo_col(k)].notna().sum())
        c = np.add.reduceat(u.astype(int), np.arange(0, n, B)) if n else np.zeros(0, int)
        res.append({'valid': valid, 'n': int(u.sum()), 'blk': c.tolist()})
    json.dump({'f': fno, 'n': n, 'g0': int(file_row0(fno) + df[SERIAL].iloc[0]), 'odo': res}, open(os.path.join(OUT, f'{fno:03d}.json'), 'w'))
    return fno, [r['n'] for r in res]


if __name__ == '__main__':
    os.makedirs(OUT, exist_ok=True)
    fs = [f for f in file_numbers() if not os.path.exists(os.path.join(OUT, f'{f:03d}.json'))]
    with Pool(10) as pool:
        for f, c in pool.imap_unordered(one, fs):
            if f % 25 == 0: print(f, c, flush=True)
