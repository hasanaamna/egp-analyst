"""Whole-run overview for the app: the 30 working arms on a 0.5 m distance grid over the whole run, using the
run index distance. Per bin and arm: the block deviation with the largest |value| (int8, 0.2 mm). Also per bin:
speed (max, m/s x10) and file number. Writes run_overview.js (window.EGP_OV).
usage: python ovbuild.py <run_index.js> <out dir>"""
import sys, json, glob, base64, numpy as np
RI, OUT = sys.argv[1], sys.argv[2]
run = json.loads(open(RI).read().split('=', 1)[1].strip().rstrip(';'))
u = np.frombuffer(base64.b64decode(run['dxCm']), np.uint8).astype(float)
for k, v in run['esc']: u[k] = v
X = np.cumsum(u) / 100
DXB = 0.5; LEN = run['lengthM']; nbin = int(np.ceil(LEN / DXB)) + 1
q = [np.load(p) for p in sorted(glob.glob('ovscan/*.npy'))]
fno = np.concatenate([np.full(len(a), i + 1) for i, a in enumerate(q)])
Q = np.concatenate(q).astype(np.int16); nA = Q.shape[1]
assert len(Q) == len(X), (len(Q), len(X))
spd = np.diff(np.append(X, X[-1])) / 0.1
bi = np.clip(np.round(X / DXB).astype(int), 0, nbin - 1)
out = np.zeros((nbin, nA), np.int16); best = np.zeros((nbin, nA), np.int16)
order = np.argsort(np.abs(Q), axis=None, kind='stable')         # write small first, biggest wins
r, c = np.unravel_index(order, Q.shape)
out[bi[r], c] = Q[r, c]
sp = np.zeros(nbin); np.maximum.at(sp, bi, spd)
fb = np.zeros(nbin, int); fb[bi] = fno                         # last file that reached the bin
# bins never reached (distance jumps) take the previous bin's file
for i in range(1, nbin):
    if fb[i] == 0: fb[i] = fb[i - 1]
ov = {'dx': DXB, 'n': nbin, 'arms': nA, 'unit': 0.2,
      'dev': base64.b64encode(out.astype(np.int8).tobytes()).decode(),
      'spd': base64.b64encode(np.clip(np.round(sp * 10), 0, 255).astype(np.uint8).tobytes()).decode(),
      'file': base64.b64encode(fb.astype(np.uint16).tobytes()).decode()}
open(f'{OUT}/run_overview.js', 'w').write('/* Whole-run overview: working arms every 0.5 m. Built by ovbuild.py. */\nwindow.EGP_OV = ' + json.dumps(ov, separators=(',', ':')) + ';\n')
print('bins', nbin, 'max |dev| mm', np.abs(out).max() * 0.2, 'p99', np.percentile(np.abs(out), 99) * 0.2)
