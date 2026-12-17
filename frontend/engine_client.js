/* VDT EGP engine client: talks to egp_engine.py on this computer (offline). The engine reads the datalogs from disk at
   full rate; the browser only holds the whole-run 0.1 s series, the distance bins and the time window on screen. */
(function (root) {
  const G = root.EGPGen;
  const F_DAC = 1, MCU_BIT = m => 2 << m, SENS_PER_MCU = 16;
  const TYPES = { f8: Float64Array, f4: Float32Array, u1: Uint8Array, u2: Uint16Array, u4: Uint32Array, i8: BigInt64Array, b1: Uint8Array };

  async function api(path, body) {
    const r = await fetch(path, body === undefined ? {} : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    const ct = r.headers.get('Content-Type') || '';
    if (!r.ok) { let m = r.statusText; try { m = (await r.json()).error || m; } catch (e) { } throw new Error(m); }
    return ct.includes('json') ? r.json() : unpack(await r.arrayBuffer());
  }
  function unpack(buf) {
    const hl = new DataView(buf).getUint32(0, true), hdr = JSON.parse(new TextDecoder().decode(new Uint8Array(buf, 4, hl))), base = 4 + hl, out = {};
    for (const [k, [t, off, n]] of Object.entries(hdr.arrays)) { const C = TYPES[t]; if (!C) throw new Error('Unknown array type ' + t); out[k] = new C(buf, base + off, n); }
    return { meta: hdr.meta, a: out };
  }
  async function available() {
    if (!/^https?:$/.test(location.protocol)) return false;
    try { const r = await fetch('/api/ping', { cache: 'no-store' }); return r.ok && (await r.json()).ok; } catch (e) { return false; }
  }
  const pick = () => api('/api/pick', {});
  const list = folder => api('/api/list?folder=' + encodeURIComponent(folder));
  const progress = () => api('/api/progress');

  /* Open files in a folder (converts any that have no cache yet). onProgress gets {done,total,file}. */
  async function open(folder, files, onProgress) {
    let busy = true;
    const poll = (async () => { while (busy) { await new Promise(r => setTimeout(r, 700)); try { const p = await progress(); if (busy && p.state === 'converting') onProgress && onProgress(p); } catch (e) { } } })();
    try { return Object.assign(await api('/api/open', { folder, files }), { folder }); } finally { busy = false; await poll; }
  }

  /* Build the screen dataset from the engine. Same fields as EGPReal.buildD, without holding rows in memory. */
  async function build(ses, P, cal, rate, DX, o = {}) {
    const nS = ses.sens.length, hpf = P.hallPerFlapper || 4, stopAct = o.stopAct ?? 25, vMove = o.vMove || 0.5, BT = 0.1;
    const sensNo = ses.sensNo, rawNames = sensNo.map(k => G.chanName(k, hpf));
    const grpBit = c => MCU_BIT(Math.min(2, Math.floor((sensNo[c] - 1) / SENS_PER_MCU)));
    const chans = [];
    sensNo.forEach((k, c) => { const nm = G.chanName(k, hpf), cv = cal ? G.calCurve(cal, nm) : null; if (cv) chans.push({ c, k, nm, cv }); });
    const N = chans.length;
    if (N < 4) throw new Error(`Only ${N} sensor channels match the calibration table names; at least 4 are needed for analysis.`);
    const th = chans.map(ch => (ch.k - 1) * 360 / nS);
    const gap = th.map((a, i) => { const d = ((th[(i + 1) % N] - a) % 360 + 360) % 360; return d || 360; });
    const opp = th.map(a => { let b = 0, bd = 1e9; th.forEach((t, j) => { const d = Math.abs(G.adiff(t, a + 180)); if (d < bd) { bd = d; b = j; } }); return b; });

    const { meta, a } = await api('/api/build', { chans: chans.map(ch => ch.c), rate, stopAct, vMove, DX });
    const nb = meta.nb, NX = meta.NX, LEN = meta.LEN;
    const T = new Float64Array(nb); for (let b = 0; b < nb; b++) T[b] = b * BT;
    const XT = a.XT, VO = a.VO, lossB = a.lossB, ODO = [];
    for (let k = 0; k < meta.nW; k++) ODO.push(a['ODO' + k]);
    const XS = new Float32Array(NX); for (let xi = 0; xi < NX; xi++) XS[xi] = xi * DX;
    const RAWR = a.RAWR, RAWM = RAWR.slice();
    for (let c = 0; c < nS; c++) {           // fill empty bins by linear interpolation; ends take the nearest value
      const o2 = c * NX; let last = -1;
      for (let xi = 0; xi < NX; xi++) {
        if (RAWM[o2 + xi] === RAWM[o2 + xi]) {
          if (last < 0 && xi > 0) for (let k = 0; k < xi; k++) RAWM[o2 + k] = RAWM[o2 + xi];
          else if (last >= 0 && xi - last > 1) for (let k = last + 1; k < xi; k++) RAWM[o2 + k] = RAWM[o2 + last] + (RAWM[o2 + xi] - RAWM[o2 + last]) * (k - last) / (xi - last);
          last = xi;
        }
      }
      if (last < 0) RAWM.fill(0, o2, o2 + NX); else for (let k = last + 1; k < NX; k++) RAWM[o2 + k] = RAWM[o2 + last];
    }
    const pickA = arr => { const out = new Float32Array(N * NX); chans.forEach((ch, i) => out.set(arr.subarray(ch.c * NX, (ch.c + 1) * NX), i * NX)); return out; };
    const CNTR = pickA(RAWR), CNTM = pickA(RAWM);
    const tot = Object.assign({ odo: 0 }, ses.tot), missRows = tot.MCU1 + tot.MCU2 + tot.MCU3;
    const Tend = T[nb - 1];
    const xAt = t => { const b = Math.max(0, Math.min(nb - 1, Math.floor(t / BT))); return XT[b] + (t - T[b]) * VO[b]; };

    // full-resolution rows of the time window on screen, fetched on demand
    const D = {};
    let win = null, pending = null;
    const MAXW = 600000;
    const fetchWin = (t0, t1) => {
      const key = t0 + '|' + t1; if (pending === key) return; pending = key;
      api(`/api/rows?t0=${t0}&t1=${t1}&max=${MAXW}`).then(({ meta: m, a: r }) => {
        if (pending !== key) return;
        const n = m.n, TR = new Float64Array(n), XR = new Float64Array(n);
        for (let i = 0; i < n; i++) { TR[i] = (r.G[i] - meta.g0) / rate; XR[i] = xAt(TR[i]); }
        win = { t0, t1, n, nS, step: m.step, G: r.G, FN: r.FN, CT: r.CT, S: r.S, R: r.R, P: r.P, Y: r.Y, V: r.V, FL: r.FL, TR, XR };
        D.win = win; pending = null; D.onWin && D.onWin();
      }).catch(e => { pending = null; console.error(e); });
    };
    const lbT = (TR, n, x) => { let lo = 0, hi = n; while (lo < hi) { const m = (lo + hi) >> 1; if (TR[m] < x) lo = m + 1; else hi = m; } return lo; };
    const covers = (t0, t1) => win && win.t0 <= t0 && win.t1 >= t1 && (t1 - t0) * rate / win.step <= MAXW * 1.01;
    const rowsIn = (t0, t1) => {
      if (!covers(t0, t1)) { const pad = Math.min(30, (t1 - t0) * 0.25); fetchWin(Math.max(0, t0 - pad), Math.min(Tend + 1, t1 + pad)); if (!win) return { T: new Float64Array(0), ch: () => new Float32Array(0) }; }
      const i0 = Math.max(0, lbT(win.TR, win.n, t0) - 1), i1 = Math.min(win.n, lbT(win.TR, win.n, t1) + 1);
      return { T: win.TR.subarray(i0, i1), ch: c => { const y = new Float32Array(i1 - i0), bit = grpBit(c); for (let i = i0; i < i1; i++) y[i - i0] = (win.FL[i] & bit) ? NaN : win.S[i * nS + c]; return y; } };
    };
    const rowAt = t => { if (!win) return 0; return Math.min(win.n - 1, lbT(win.TR, win.n, t)); };
    const flagText = i => { if (!win) return ''; const fl = win.FL[i], q = []; if (fl & F_DAC) q.push('DAC missing'); for (let m = 0; m < 3; m++) if (fl & MCU_BIT(m)) q.push('MCU' + (m + 1) + ' missing'); return q.join(', '); };
    const g0 = meta.g0, gLast = meta.gLast;
    const ds = { engine: true, folder: ses.folder, n: ses.rows, nS, nO: ses.odo.length, nW: ses.wheel.length, step: 1, clipped: ses.clipped || 0,
      files: ses.files.map(f => ({ name: f.name, rows: f.rows, miss: f.miss, fileNo: f.fileNo })), sensNo,
      cols: { H: ses.header, sens: sensNo, sensNo, odoNames: ses.odo, wheelNames: ses.wheel },
      G: new Proxy({}, { get: (o2, k) => (+k === 0 ? g0 : gLast) }) };
    const P2 = Object.assign({}, P, { serial: P.serial, n: nS });
    return Object.assign(D, {
      real: true, engine: true, ds, P: P2, rate, vMove, stopAct, N, nRaw: nS, NX, OD: P.od, ID: P.od - 2 * P.wt, K: 0, th, gap, opp,
      names: chans.map(ch => ch.nm), rawNames, chans, uncal: sensNo.filter((k, c) => !chans.some(ch => ch.c === c)).map(k => G.chanName(k, hpf)),
      CAL: chans.map(ch => ch.cv.c), CALD: chans.map(ch => ch.cv.d), PUSH: cal.depth, cal,
      LEN, XS, CNT: CNTM, CNTM, CNTR, RAWM, RAWR, ROLLX: a.ROLLX, PITCHX: a.PITCHX, YAWX: a.YAWX,
      T, XT, ODO, SEL: XT, odoDist: meta.odoDist, wheelNames: ses.wheel, VO, HALL: a.HALL, RT: a.RT, PT: a.PT, YT: a.YT, n: nb, Tend, xg: [0, 0], gi: [0, 0],
      RUN: { gap: [-1, -1], overlap: [-1, -1] }, dead: -1, deadFrom: Infinity, markers: [], welds: [], feats: [], bends: [],
      lossRuns: meta.lossRuns, files: meta.files, tot, missRows, TR: null, XR: null, rowAt, xAt, rowsIn, flagText, win: null,
      x0off: 0, stoppedS: meta.stoppedS
    });
  }

  root.EGPEngine = { available, pick, list, open, build };
})(typeof window !== 'undefined' ? window : globalThis);
