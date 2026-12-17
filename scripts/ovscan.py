"""Whole-run overview: per 0.1 s block and working arm, the deviation (mm) of the arm with the largest |deviation|
from its own running baseline (median of the previous/next 3 s). Output ovscan/NNN.npy, int8 at 0.2 mm, blocks x 30."""
import sys, os, numpy as np, pandas as pd
from multiprocessing import Pool
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from load import CAL, LIVE
from layout import chname, datalog, file_numbers
OUT = 'ovscan'; B = 150


def one(fno):
    p = datalog(fno)
    df = pd.read_csv(p, usecols=[chname(k) for k in LIVE])
    raw = df.to_numpy(dtype=np.float64); n = len(raw)
    D = np.empty((n, len(LIVE)), np.float32)
    for j, k in enumerate(LIVE):
        c, d = CAL[chname(k)]; D[:, j] = np.interp(np.nan_to_num(raw[:, j], nan=c[0]), c, d)
    nb = (n + B - 1) // B
    bm = np.add.reduceat(D, np.arange(0, n, B), axis=0) / np.diff(np.append(np.arange(0, n, B), n))[:, None]
    base = pd.DataFrame(bm).rolling(61, center=True, min_periods=5).median().to_numpy()
    mx = np.maximum.reduceat(D, np.arange(0, n, B), axis=0); mn = np.minimum.reduceat(D, np.arange(0, n, B), axis=0)
    up, dn = mx - base, mn - base
    dev = np.where(np.abs(up) >= np.abs(dn), up, dn)
    q = np.clip(np.round(np.nan_to_num(dev) / 0.2), -127, 127).astype(np.int8)
    np.save(os.path.join(OUT, f'{fno:03d}.npy'), q)
    return fno, nb


if __name__ == '__main__':
    os.makedirs(OUT, exist_ok=True)
    fs = [f for f in file_numbers() if not os.path.exists(os.path.join(OUT, f'{f:03d}.npy'))]
    with Pool(10) as pool:
        for f, nb in pool.imap_unordered(one, fs):
            if f % 50 == 0: print(f, nb, flush=True)
