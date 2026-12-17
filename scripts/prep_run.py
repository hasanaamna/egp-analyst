"""Run preparation for one run (all values come from the scans and the pipebook given on the command line).

Builds the distance map GLOBAL_ROW -> pipeline distance (m from pipebook start) from three sources together:
  1. moving time: a 0.1 s block counts as moving when the median arm activity of the healthy channels is over ACT mm
     (odometer counts are not usable on this run);
  2. pipebook length: in-pipe moving time is scaled to the pipebook's cumulative joint length (17,431.5 m);
  3. IMU bends: yaw changes over 60 m windows are matched to the pipebook's bends of 7 deg or more; a match with the
     same sign and 0.5-2x the angle inside +-SEARCH m becomes an anchor, and distance between anchors is rescaled.
Weld-like events (most healthy arms kicking together) are mapped to distance and compared with pipebook welds.
Writes run_index.js (window.EGP_RUN) and run_index_report.txt.
usage: python prep_run.py <pipebook.json> <out dir> [run name] [rows per second]
"""
import sys, json, glob, base64, numpy as np

PB, OUT = sys.argv[1], sys.argv[2]
import os
RUN_ID = sys.argv[3] if len(sys.argv) > 3 else os.path.basename(os.path.abspath(OUT))
RATE = int(sys.argv[4]) if len(sys.argv) > 4 else 1500    # tool sample rate, rows per second (working value)
ACT, SEARCH, BT = 0.1, 400.0, 0.1
pb = json.load(open(PB))
joints = [p for p in pb if p['len']]
LEN = pb[-1]['x']
weldX = np.array([p['x'] for p in pb])                      # weld at the start of every joint and at the end
import re
def deg(v):
    m = re.match(r'\s*(\d+)\D*(\d+)?', str(v));  return float(m.group(1)) + (float(m.group(2)) / 60 if m.group(2) else 0)
bends = [(p['x'] + p['len'] / 2, p['btype'].replace('/', '').strip().upper(), deg(p['bdeg'])) for p in joints if p['bdeg']]
wall = []
for a, b in zip(joints[:-1], joints[1:]):
    if a['thk'] != b['thk']: wall.append((b['x'], a['thk'], b['thk']))

files = []
for p in sorted(glob.glob('scan2/*.json')):
    d = json.load(open(p))
    blk = np.array([[x[0], x[1], x[2], np.nan if x[3] is None else x[3], np.nan if x[4] is None else x[4], np.nan if x[5] is None else x[5]] for x in d['blk']])
    files.append((d['f'], d['g0'], d['n'], blk, d['ev']))
blk = np.concatenate([f[3] for f in files])
fileOf = np.concatenate([np.full(len(f[3]), f[0]) for f in files])
act, pitch, yaw = blk[:, 1], blk[:, 4], blk[:, 5]

# moving flag with a 5-block majority
mv = act > ACT
s = np.convolve(mv.astype(int), np.ones(5, int), 'same'); mv = s >= 3
# in pipe: tool roughly horizontal for a sustained time; handling/loading has pitch near 80 deg
hor = np.abs(np.nan_to_num(pitch, nan=90)) < 30
hs = np.convolve(hor.astype(int), np.ones(600, int), 'same') > 540
i0 = int(np.argmax(hs & mv)); i1 = len(hs) - 1 - int(np.argmax((hs & mv)[::-1]))
mv[:i0] = False; mv[i1 + 1:] = False
cm = np.concatenate([[0], np.cumsum(mv)]) * BT                # moving seconds before each block
tmove = cm[i1 + 1] - cm[i0]
x0 = (cm[:-1] - cm[i0]) / tmove * LEN                         # first estimate: uniform speed over moving time

# IMU bend anchors
ok = np.isfinite(yaw) & mv
yu = np.degrees(np.unwrap(np.radians(np.where(np.isfinite(yaw), yaw, 0))))
idx = np.flatnonzero(ok)
grid = np.arange(0, LEN, 5.0)
yg = np.interp(grid, x0[idx], yu[idx])
anch = [(i0, 0.0, 'launch (first moving block in pipe)'), (i1, LEN, 'receive (last moving block in pipe)')]
matches = []
for xb, bt, deg in bends:
    if deg < 7 or not bt: continue
    sgn = -1 if bt.upper().startswith('HL') else 1 if bt.upper().startswith('HR') else 0
    if not sgn: continue
    m = np.flatnonzero((grid > xb - SEARCH) & (grid < xb + SEARCH) & (grid > 30) & (grid < LEN - 30))
    if not len(m): continue
    dch = yg[np.minimum(m + 6, len(yg) - 1)] - yg[np.maximum(m - 6, 0)]
    j = m[int(np.argmax(dch * sgn))]; got = (yg[min(j + 6, len(yg) - 1)] - yg[max(j - 6, 0)])
    good = got * sgn > 0 and 0.5 <= abs(got) / deg <= 2 and abs(grid[j] - xb) <= 250
    matches.append((xb, bt, deg, grid[j], round(float(got), 1), good))
    if good:
        bi = int(np.argmin(np.abs(x0 - grid[j]) + (~mv) * 1e9))
        anch.append((bi, xb, f'{bt} {deg:g} deg bend, pipebook {xb:.0f} m, IMU {got:+.1f} deg at {grid[j]:.0f} m'))
anch.sort()
# keep anchors that keep distance increasing
A = [anch[0]]
for a in anch[1:]:
    if a[1] > A[-1][1] + 50 and a[0] > A[-1][0]: A.append(a)
# piecewise rescale of moving time between anchors
x = np.zeros(len(blk))
for (ba, xa, _), (bb, xb, _) in zip(A[:-1], A[1:]):
    ta, tb = cm[ba], cm[bb]
    sl = slice(ba, bb + 1)
    x[sl] = xa + (cm[:-1][sl] - ta) / max(tb - ta, 1e-9) * (xb - xa)
x[:A[0][0]] = 0; x[A[-1][0]:] = LEN
x = np.maximum.accumulate(x)

# weld-like events vs pipebook welds
ev = [(f[0], e['g'], e['frac'], e['amp']) for f in files for e in f[4]]
g_blk = blk[:, 0]
def xAt(g):
    k = int(np.searchsorted(g_blk, g, 'right') - 1); return float(x[max(k, 0)])
evx = np.array([xAt(e[1]) for e in ev]) if ev else np.zeros(0)
dn = np.array([np.min(np.abs(weldX - v)) for v in evx]) if len(evx) else np.zeros(0)
inp = (evx > 0) & (evx < LEN)
# isolated events (not inside a burst of events closer than 3 m) are the weld candidates
iso = np.ones(len(evx), bool)
for k in range(len(evx)):
    near = np.abs(evx - evx[k]) < 3; iso[k] = near.sum() == 1
cand = inp & iso
within = lambda tol: int((dn[cand] <= tol).sum())

# encode: per file g0 and per-block x deltas in cm (Uint8; bigger steps use an escape list)
dx = np.diff(np.concatenate([[0.0], x])) * 100
step = np.rint(dx).astype(int)
# carry rounding so the cumulative sum stays exact to 1 cm
acc = np.rint(np.cumsum(dx)).astype(int); step = np.diff(np.concatenate([[0], acc]))
esc = [(int(k), int(v)) for k, v in enumerate(step) if v > 254 or v < 0]
u8 = np.clip(step, 0, 255).astype(np.uint8); u8[[k for k, _ in esc]] = 255
fl = [[int(f[0]), int(f[1]), int(len(f[3]))] for f in files]
run = {
    'id': RUN_ID, 'rate': RATE, 'blockRows': int(RATE * BT), 'lengthM': LEN, 'files': fl,
    'dxCm': base64.b64encode(u8.tobytes()).decode(), 'esc': esc,
    'moving': {'act_mm': ACT, 'movingS': round(float(tmove), 1), 'avgMoving_mps': round(LEN / tmove, 2), 'firstBlock': int(i0), 'lastBlock': int(i1)},
    'anchors': [{'block': int(b), 'g': int(g_blk[b]), 'x': round(float(v), 2), 'why': w} for b, v, w in A],
    'pipebook': {
        'source': os.path.basename(PB), 'ch0': pb[0]['ch'],
        'joints': [[round(p['x'], 3), p['len'], p['thk'], p['pipe']] for p in joints],
        'bends': [[round(b[0], 1), b[1], b[2]] for b in bends],
        'wall': [[round(w[0], 2), w[1], w[2]] for w in wall],
        'crossings': [[round(p['x'], 1), p['cross']] for p in joints if p['cross']],
    },
    'imuBends': [{'pipebookX': round(m[0], 1), 'type': m[1], 'deg': m[2], 'imuX': float(m[3]), 'imuDeg': m[4], 'used': bool(m[5])} for m in matches],
    'events': [[int(e[1]), round(float(v), 2), e[2], e[3], bool(c)] for e, v, c in zip(ev, evx, cand)],
}
open(f'{OUT}/run_index.js', 'w').write(f'/* Run index for {RUN_ID}: distance map, pipebook and IMU anchors. Built by prep_run.py. */\nwindow.EGP_RUN = ' + json.dumps(run, separators=(',', ':')) + ';\n')

R = []
R.append(f'RUN INDEX: {RUN_ID}')
R.append(f'Pipebook length {LEN:.1f} m, {len(joints)} joints, {len(weldX)} girth welds, {len(bends)} bends, {len(wall)} wall thickness changes')
R.append(f'In-pipe: block {i0} (file {fileOf[i0]}) to block {i1} (file {fileOf[i1]}); moving time {tmove:.0f} s of {(i1 - i0) * BT:.0f} s; average moving speed {LEN / tmove:.2f} m/s')
R.append('\nIMU bend matching (pipebook bends of 7 deg or more, search +-%d m):' % SEARCH)
for m in matches: R.append(f'  {m[1]:>6} {m[2]:5.1f} deg at {m[0]:8.1f} m -> IMU {m[4]:+6.1f} deg at {m[3]:8.1f} m  offset {m[3] - m[0]:+6.0f} m  {"ANCHOR" if m[5] else "not used"}')
R.append('\nAnchors used:')
for b, v, w in A: R.append(f'  block {b:7d} file {fileOf[b]:3d}  x {v:9.1f} m  {w}')
R.append(f'\nWeld-like events: {len(ev)} in all, {int(inp.sum())} in pipe, {int(cand.sum())} isolated (not in a burst).')
R.append(f'  Isolated events within 1 m of a pipebook weld: {within(1)}, within 2 m: {within(2)}, within 3 m: {within(3)}; a random position would give about {2 / 11.93 * 100:.0f}% / {4 / 11.93 * 100:.0f}% / {6 / 11.93 * 100:.0f}%.')
R.append(f'  The tool registered about {int(cand.sum())} of {len(weldX)} pipebook welds; the rest are filled from the pipebook.')
open(f'{OUT}/run_index_report.txt', 'w').write('\n'.join(R) + '\n')
print('\n'.join(R))
