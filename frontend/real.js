/* VDT EGP real-data loader. Reads the tool's original datalog CSV files (one per raw log file) and builds the
   dataset the analyst screens use. Nothing is dropped: rows with a missing MCU and stops are kept as flags.
   Only the original datalog layout is read:
     SerialNo, ROLL, PITCH, YAW, ODDO1, ODDO1_SPEED, ODDO2, ODDO2_SPEED, VELOCITY, BATTERY_PERCENTAGE, BATTERY_VOLTAGE,
     TEMP1, TEMP2, Filename, F1H1..F1H4, F1P1, ... F12H1..F12H4, F12P4, M1H1..M1H4, M1P1, ... M4H4, M4P4,
     ScaledM1H1, Oddometer_count_1, ... ScaledM4H1, Oddometer_count_4, ODDO4, ODDO3
   FnHk are the Hall channels (sensor number (n-1)*4 + k, so F5H1 is sensor 17); the FnPk columns are not used.
   MnHk are the four odometer wheel MCUs. SerialNo restarts at 0 in every file and Filename is the raw file number,
   so the row number in the whole run is the file's first row (from the tool profile, else the rows of the files
   loaded before it) plus SerialNo. The sensor count comes from the header, never from code. */
(function (root) {
  const G = root.EGPGen;
  const F_DAC = 1, MCU_BIT = m => 2 << m;                     // flag bits per row: 1 DAC (IMU blank), 2/4/8 flapper MCU1-3 missing
  const SENS_PER_MCU = 16;
  const REQUIRED = ['SERIALNO', 'FILENAME', 'ROLL', 'PITCH', 'YAW'];

  function detectCols(h) {
    const H = h.map(s => s.trim()), U = H.map(s => s.toUpperCase());
    const find = re => U.findIndex(c => re.test(c));
    const sens = [];
    U.forEach((c, i) => { const m = /^F(\d+)H(\d+)$/.exec(c); if (m) sens.push([(+m[1] - 1) * 4 + +m[2], i]); });
    sens.sort((a, b) => a[0] - b[0]);
    const odoRaw = []; U.forEach((c, i) => { if (/^M\d+H\d+$/.test(c)) odoRaw.push(i); });
    const wheel = []; U.forEach((c, i) => { const m = /^ODDO(\d+)$/.exec(c); if (m) wheel.push([+m[1], i]); }); wheel.sort((a, b) => a[0] - b[0]);
    return {
      H, sens: sens.map(s => s[1]), sensNo: sens.map(s => s[0]), odoRaw, odoNames: odoRaw.map(i => H[i]), wheel: wheel.map(w => w[1]), wheelNames: wheel.map(w => H[w[1]]),
      missing: REQUIRED.filter(r => !U.includes(r)),
      serial: find(/^SERIALNO$/), file: find(/^FILENAME$/),
      roll: find(/^ROLL$/), pitch: find(/^PITCH$/), yaw: find(/^YAW$/), vel: find(/^VELOCITY$/)
    };
  }
  const isCalHeader = line => /(^|,)\s*depth\s*(,|$)/i.test(line) && /F\d+H\d+/i.test(line);

  /* Read the CSV files into typed arrays. files: File objects (browser) or {name,size,slice} look-alikes. */
  async function readFiles(files, opt = {}) {
    // step: keep every step-th row of each file (1 = every row). The caller picks it from the total size so that any
    // number of files fits in memory; odometer distance is cumulative, so it is not affected.
    const maxRows = opt.maxRows || 4e8, step = Math.max(1, Math.round(opt.step || 1)), prog = opt.onProgress || (() => {});
    let fileRow0 = null;                                         // first global row of each file number, from the tool profile
    files = [...files].sort((a, b) => a.name.localeCompare(b.name, undefined, { numeric: true }));
    let cols = null, nS = 0, nO = 0, nW = 0, n = 0, cap = 0, A = null;
    const alloc = c => {
      const B = { S: new Uint16Array(c * nS), O: new Uint16Array(c * Math.max(1, nO)), W: new Float64Array(c * Math.max(1, nW)), G: new Float64Array(c), FN: new Uint16Array(c), CT: new Uint32Array(c),
        R: new Float32Array(c), P: new Float32Array(c), Y: new Float32Array(c), V: new Float32Array(c), FL: new Uint8Array(c) };
      if (A) for (const k in B) B[k].set(A[k]);
      A = B; cap = c;
    };
    const out = { files: [], truncated: false, clipped: 0 };
    for (let fi = 0; fi < files.length; fi++) {
      const f = files[fi];
      if (n >= maxRows) { out.truncated = true; out.notRead = files.slice(fi).map(q => q.name); break; }
      const info = { name: f.name, size: f.size, row0: n, rows: 0, rawRows: 0, miss: { DAC: 0, MCU1: 0, MCU2: 0, MCU3: 0 }, odoOff: 0, fileNo: null, cut: false };
      let g0 = null;                                            // row number in the whole run of this file's SerialNo 0
      let pos = 0, carry = '', first = true, c = null;
      const CH = 16 << 20;
      while (pos < f.size) {
        const txt = carry + await f.slice(pos, pos + CH).text(); pos += CH;
        const lines = txt.split('\n'); carry = pos < f.size ? lines.pop() : '';
        for (let l of lines) {
          if (l.charCodeAt(l.length - 1) === 13) l = l.slice(0, -1);
          if (!l) continue;
          if (first) {
            first = false; l = l.replace(/^﻿/, '');
            if (isCalHeader(l)) throw new Error(f.name + ' is a calibration table, not tool data: load it with Load calibration.');
            c = detectCols(l.split(','));
            if (!c.sens.length || c.missing.length) throw new Error(`${f.name} is not an original EGP datalog: ${c.sens.length ? 'missing ' + c.missing.join(', ') : 'no Hall columns (F1H1, F1H2 ...)'} in the header.`);
            if (!cols) { cols = c; nS = c.sens.length; nO = c.odoRaw.length; nW = c.wheel.length; alloc(Math.min(maxRows, 1 << 17)); fileRow0 = (typeof opt.fileRow0 === 'function' ? opt.fileRow0(nS) : opt.fileRow0) || null; }
            else if (c.sens.length !== nS) throw new Error(`${f.name} has ${c.sens.length} sensor columns; the first file had ${nS}. Load files from one tool at a time.`);
            continue;
          }
          if (info.rawRows++ % step) continue;                 // decimation: skip without parsing
          if (n >= maxRows) { info.cut = true; out.truncated = true; break; }
          if (n >= cap) alloc(Math.min(maxRows, cap * 2));
          const p = l.split(','), o = n * nS;
          let fl = 0;
          const blank = [0, 0, 0], zero = [0, 0, 0], per = [0, 0, 0];
          for (let s = 0; s < nS; s++) {
            const v = p[c.sens[s]], m = Math.min(2, Math.floor((cols.sensNo[s] - 1) / SENS_PER_MCU));
            per[m]++;
            if (v === undefined || v === '') { blank[m]++; A.S[o + s] = 0; continue; }
            let x = +v; if (x > 65535) { x = 65535; out.clipped++; } else if (!(x >= 0)) x = 0;
            if (x === 0) zero[m]++;
            A.S[o + s] = x;
          }
          // an MCU counts as missing when any of its Hall values is blank, or all of them are 0
          for (let m = 0; m < 3; m++) if (per[m] && (blank[m] || zero[m] === per[m])) fl |= MCU_BIT(m);
          for (let k = 0; k < nO; k++) { const v = p[c.odoRaw[k]]; A.O[n * nO + k] = v ? Math.min(65535, +v) : 0; }
          for (let k = 0; k < nW; k++) { const v = p[c.wheel[k]]; A.W[n * nW + k] = v === undefined || v === '' ? NaN : +v; }
          const num = i => (i >= 0 && p[i] !== undefined && p[i] !== '') ? +p[i] : NaN;
          const fno = num(c.file), sn = num(c.serial);
          if (g0 == null) g0 = fileRow0 && fno >= 1 && fileRow0[fno - 1] != null ? fileRow0[fno - 1] : (n ? A.G[n - 1] + 1 : 0) - (sn >= 0 ? sn : 0);
          A.G[n] = g0 + (sn >= 0 ? sn : info.rows);
          A.FN[n] = fno >= 0 ? fno : fi + 1;
          A.CT[n] = sn >= 0 ? sn : info.rows;
          A.R[n] = num(c.roll); A.P[n] = num(c.pitch); A.Y[n] = num(c.yaw); A.V[n] = num(c.vel);
          if (p[c.roll] === '' || p[c.roll] === undefined) fl |= F_DAC;
          A.FL[n] = fl;
          if (fl & F_DAC) info.miss.DAC++; for (let m = 0; m < 3; m++) if (fl & MCU_BIT(m)) info.miss['MCU' + (m + 1)]++;
          if (info.fileNo == null) info.fileNo = A.FN[n];
          n++; info.rows++;
        }
        prog({ file: fi + 1, files: files.length, name: f.name, rows: n, pct: Math.min(100, pos / f.size * 100) });
        if (info.cut) break;
      }
      out.files.push(info);
    }
    if (!n) throw new Error('No data rows found.');
    for (const k in A) A[k] = A[k].subarray(0, k === 'S' ? n * nS : k === 'O' ? n * Math.max(1, nO) : k === 'W' ? n * Math.max(1, nW) : n);
    return Object.assign(out, A, { n, nS, nO, nW, step, cols, sensNo: cols.sensNo });
  }

  /* Build the screen dataset from loaded rows.
     P: tool profile, cal: calibration ({plates, depth, ch}), rate: rows per second, DX: distance bin (m).
     Distance: the run's odometer channels do not give distance (DAC ODO1/ODO2 fixed at 1, ODO MCU blocks behave
     like noisy analogue values), so distance is estimated: moving speed = run length / (run rows / rate), and a
     0.1 s block counts as stopped when the calibrated Hall channels hardly change (activity under o.stopAct counts). */
  function buildD(ds, P, cal, rate, DX, o = {}) {
    const n = ds.n, nS = ds.nS, Sv = ds.S, hpf = P.hallPerFlapper || 4, stopAct = o.stopAct ?? 25;
    const rawNames = ds.sensNo.map(k => G.chanName(k, hpf));
    const grpBit = c => MCU_BIT(Math.min(2, Math.floor((ds.sensNo[c] - 1) / SENS_PER_MCU)));
    const chans = [];
    ds.sensNo.forEach((k, c) => { const nm = G.chanName(k, hpf), cv = cal ? G.calCurve(cal, nm) : null; if (cv) chans.push({ c, k, nm, cv }); });
    const N = chans.length;
    if (N < 4) throw new Error(`Only ${N} sensor channels match the calibration table names; at least 4 are needed for analysis.`);
    const th = chans.map(ch => (ch.k - 1) * 360 / nS);                     // Halls assumed evenly spaced round the tool
    const gap = th.map((a, i) => { const d = ((th[(i + 1) % N] - a) % 360 + 360) % 360; return d || 360; });
    const opp = th.map(a => { let b = 0, bd = 1e9; th.forEach((t, j) => { const d = Math.abs(G.adiff(t, a + 180)); if (d < bd) { bd = d; b = j; } }); return b; });

    const g0 = ds.G[0], TR = new Float64Array(n);
    for (let i = 0; i < n; i++) TR[i] = (ds.G[i] - g0) / rate;
    const BT = 0.1, nb = Math.floor(TR[n - 1] / BT) + 1;
    const cnt = new Uint32Array(nb), act = new Float32Array(nb), HALL = new Float64Array(nb);
    const rs = new Float64Array(nb), rc = new Float64Array(nb), ps = new Float64Array(nb), ys = new Float64Array(nb), yc = new Float64Array(nb), pn = new Uint32Array(nb);
    { // per-block activity: mean over calibrated channels of (max - min) inside the block
      let b0 = 0, i0 = 0;
      const flush = (b, a, z) => {
        let s = 0, m = 0, h = 0, hn = 0;
        for (const ch of chans) { let lo = 1e9, hi = -1; const bit = grpBit(ch.c); for (let i = a; i < z; i++) { if (ds.FL[i] & bit) continue; const v = Sv[i * nS + ch.c]; if (v < lo) lo = v; if (v > hi) hi = v; if (ch === chans[0]) { h += v; hn++; } } if (hi >= 0) { s += hi - lo; m++; } }
        act[b] = m ? s / m : NaN; HALL[b] = hn ? h / hn : NaN;
      };
      for (let i = 0; i <= n; i++) {
        const b = i < n ? Math.floor(TR[i] / BT) : -1;
        if (b !== b0) { if (i > i0) flush(b0, i0, i); b0 = b; i0 = i; }
        if (i === n) break;
        cnt[b]++;
        if (!(ds.FL[i] & F_DAC) && ds.R[i] === ds.R[i]) { rs[b] += Math.sin(ds.R[i] * Math.PI / 180); rc[b] += Math.cos(ds.R[i] * Math.PI / 180); ps[b] += ds.P[i]; ys[b] += Math.sin(ds.Y[i] * Math.PI / 180); yc[b] += Math.cos(ds.Y[i] * Math.PI / 180); pn[b]++; }
      }
    }
    const vMove = o.vMove || 0.5;                              // assumed moving speed, m/s (Settings)
    const T = new Float64Array(nb), VO = new Float64Array(nb), XT = new Float64Array(nb), RT = new Float64Array(nb), PT = new Float64Array(nb), YT = new Float64Array(nb);
    const lossB = new Uint8Array(nb);
    let lr = 0, lp = 0, ly = 0;
    for (let b = 0; b < nb; b++) {
      T[b] = b * BT;
      if (!cnt[b]) { lossB[b] = 1; VO[b] = vMove; HALL[b] = b ? HALL[b - 1] : NaN; }
      else VO[b] = act[b] < stopAct ? 0 : vMove;
      if (pn[b]) { lr = Math.atan2(rs[b], rc[b]) * 180 / Math.PI; lp = ps[b] / pn[b]; ly = Math.atan2(ys[b], yc[b]) * 180 / Math.PI; }
      RT[b] = lr; PT[b] = lp; YT[b] = ly;
      if (b) XT[b] = XT[b - 1] + VO[b - 1] * BT;
    }
    const nW = ds.nW || 0, ODO = [];
    let odoDist = false;
    if (nW) {
      // odometer wheels: ODDOk is the distance of wheel k in mm. Per 0.1 s block, each wheel's advance is summed over
      // consecutive rows (steps below 0 or over 60 mm per row are glitches or file gaps and count as 0); the
      // distance is the highest wheel each block (a slipping wheel reads short), speed is taken over 1 s.
      const inc = new Float64Array(nb * nW);
      for (let i = 1; i < n; i++) {
        if (ds.G[i] - ds.G[i - 1] !== (ds.step || 1)) continue;
        const b = Math.min(nb - 1, Math.floor(TR[i] / BT));
        for (let k = 0; k < nW; k++) { const d = ds.W[i * nW + k] - ds.W[(i - 1) * nW + k]; if (d > 0 && d < 60 * (ds.step || 1)) inc[b * nW + k] += d / 1000; }
      }
      let tot = 0; for (let j = 0; j < inc.length; j++) tot += inc[j];
      if (tot > 0.5) {
        odoDist = true;
        for (let k = 0; k < nW; k++) { const a = new Float64Array(nb); for (let b = 1; b < nb; b++) a[b] = a[b - 1] + inc[(b - 1) * nW + k]; ODO.push(a); }
        XT[0] = 0; for (let b = 1; b < nb; b++) { let m = 0; for (let k = 0; k < nW; k++) m = Math.max(m, inc[(b - 1) * nW + k]); XT[b] = XT[b - 1] + m; }
        for (let b = 0; b < nb; b++) { const a = Math.max(0, b - 5), z = Math.min(nb - 1, b + 5); VO[b] = z > a ? (XT[z] - XT[a]) / ((z - a) * BT) : 0; if (VO[b] < 0.01) VO[b] = 0; }
      }
    }
    // without odometer distance: a lone moving or stopped block between two of the other kind is noise: 5-block majority
    if (!odoDist) { const st = Array.from(VO, v => v === 0 ? 1 : 0); for (let b = 2; b < nb - 2; b++) { const s = st[b - 2] + st[b - 1] + st[b] + st[b + 1] + st[b + 2]; VO[b] = lossB[b] ? vMove : s >= 3 ? 0 : vMove; } for (let b = 1; b < nb; b++) XT[b] = XT[b - 1] + VO[b - 1] * BT; }
    const XR = new Float64Array(n);
    for (let i = 0; i < n; i++) { const b = Math.min(nb - 1, Math.floor(TR[i] / BT)); XR[i] = XT[b] + (TR[i] - T[b]) * VO[b]; }
    const LEN = Math.max(DX * 4, XR[n - 1]), NX = Math.floor(LEN / DX) + 1, XS = new Float32Array(NX);
    for (let xi = 0; xi < NX; xi++) XS[xi] = xi * DX;

    // distance bins for every raw channel; analysis channels are a subset
    const RAWR = new Float32Array(nS * NX), RAWN = new Uint32Array(nS * NX);
    const bs = new Float64Array(NX * 2), bn = new Uint32Array(NX), ROLLX = new Float32Array(NX), PITCHX = new Float32Array(NX), YAWX = new Float32Array(NX), bp = new Float64Array(NX), by = new Float64Array(NX * 2);
    for (let i = 0; i < n; i++) {
      const xi = Math.min(NX - 1, Math.round(XR[i] / DX)), fl = ds.FL[i];
      for (let c = 0; c < nS; c++) { if (fl & grpBit(c)) continue; RAWR[c * NX + xi] += Sv[i * nS + c]; RAWN[c * NX + xi]++; }
      if (!(fl & F_DAC) && ds.R[i] === ds.R[i]) { const r = ds.R[i] * Math.PI / 180, y = ds.Y[i] * Math.PI / 180; bs[xi * 2] += Math.sin(r); bs[xi * 2 + 1] += Math.cos(r); bp[xi] += ds.P[i]; by[xi * 2] += Math.sin(y); by[xi * 2 + 1] += Math.cos(y); bn[xi]++; }
    }
    for (let k = 0; k < nS * NX; k++) RAWR[k] = RAWN[k] ? RAWR[k] / RAWN[k] : NaN;
    const RAWM = RAWR.slice();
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
    let r0 = 0, p0 = 0, y0 = 0, yUn = 0, yPrev = null;
    for (let xi = 0; xi < NX; xi++) {
      if (bn[xi]) { r0 = Math.atan2(bs[xi * 2], bs[xi * 2 + 1]) * 180 / Math.PI; p0 = bp[xi] / bn[xi]; y0 = Math.atan2(by[xi * 2], by[xi * 2 + 1]) * 180 / Math.PI; }
      if (yPrev != null) yUn += G.adiff(y0, yPrev); else yUn = y0; yPrev = y0;    // unwrap yaw so a pass through ±180 is not a bend
      ROLLX[xi] = r0; PITCHX[xi] = p0; YAWX[xi] = yUn;
    }
    const pick = arr => { const out = new Float32Array(N * NX); chans.forEach((ch, i) => out.set(arr.subarray(ch.c * NX, (ch.c + 1) * NX), i * NX)); return out; };
    const CNTR = pick(RAWR), CNTM = pick(RAWM);

    // data loss: 0.1 s blocks with no rows (between files that are not consecutive)
    const lossRuns = []; { let s = -1; for (let b = 0; b <= nb; b++) { const l = b < nb && lossB[b]; if (l && s < 0) s = b; else if (!l && s >= 0) { lossRuns.push([s, b - 1, 'No rows between loaded files; not inspected']); s = -1; } } }

    const files = ds.files.map(f => {
      const a = f.row0, z = f.row0 + f.rows - 1, st = [];
      if (f.miss.DAC) st.push(['warn', `${f.miss.DAC.toLocaleString('en-US')} rows without DAC (IMU)`, 'kept, flagged']);
      ['MCU1', 'MCU2', 'MCU3'].forEach(m => { if (f.miss[m]) st.push(['bad', `${f.miss[m].toLocaleString('en-US')} rows without ${m}`, 'kept, sensors blank, flagged']); });
      if (f.cut) st.push(['bad', 'Row limit reached', 'rest of file not read']);
      return { name: f.name, t0: TR[a], t1: TR[z], exp: f.rows, found: f.rawRows || f.rows, st, x0: XR[a], x1: XR[z], fileNo: f.fileNo };
    });
    const tot = { DAC: 0, MCU1: 0, MCU2: 0, MCU3: 0, odo: 0 }; ds.files.forEach(f => { for (const k in f.miss) tot[k] += f.miss[k]; tot.odo += f.odoOff; });

    const lbT = x => { let lo = 0, hi = n; while (lo < hi) { const m = (lo + hi) >> 1; if (TR[m] < x) lo = m + 1; else hi = m; } return lo; };
    const rowAt = t => Math.min(n - 1, lbT(t));
    const xAt = t => { const i = rowAt(t); return XR[i]; };
    const flagText = i => { const fl = ds.FL[i], a = []; if (fl & F_DAC) a.push('DAC missing'); for (let m = 0; m < 3; m++) if (fl & MCU_BIT(m)) a.push('MCU' + (m + 1) + ' missing'); return a.join(', '); };
    const rowsIn = (t0, t1) => {
      const i0 = Math.max(0, lbT(t0) - 1), i1 = Math.min(n, lbT(t1) + 1);
      return { T: TR.subarray(i0, i1), ch: c => { const y = new Float32Array(i1 - i0), bit = grpBit(c); for (let i = i0; i < i1; i++) y[i - i0] = (ds.FL[i] & bit) ? NaN : Sv[i * nS + c]; return y; } };
    };
    const missRows = tot.MCU1 + tot.MCU2 + tot.MCU3;
    const P2 = Object.assign({}, P, { serial: P.serial, n: nS });
    return {
      real: true, ds, P: P2, rate, vMove, stopAct, N, nRaw: nS, NX, OD: P.od, ID: P.od - 2 * P.wt, K: 0, th, gap, opp,
      names: chans.map(ch => ch.nm), rawNames, chans, uncal: ds.sensNo.filter((k, c) => !chans.some(ch => ch.c === c)).map(k => G.chanName(k, hpf)),
      CAL: chans.map(ch => ch.cv.c), CALD: chans.map(ch => ch.cv.d), PUSH: cal.depth, cal,
      LEN, XS, CNT: CNTM, CNTM, CNTR, RAWM, RAWR, ROLLX, PITCHX, YAWX,
      T, XT, ODO, SEL: XT, odoDist, wheelNames: ds.cols.wheelNames || [], VO, HALL, RT, PT, YT, n: nb, Tend: T[nb - 1], xg: [0, 0], gi: [0, 0],
      RUN: { gap: [-1, -1], overlap: [-1, -1] }, dead: -1, deadFrom: Infinity, markers: [], welds: [], feats: [], bends: [],
      lossRuns, files, tot, missRows, TR, XR, rowAt, xAt, rowsIn, flagText,
      x0off: odoDist ? 0 : g0 / rate * vMove,
      stoppedS: VO.reduce((s, v, b) => s + (v === 0 && !lossB[b] ? BT : 0), 0)
    };
  }

  const api = { readFiles, buildD, detectCols, isCalHeader };
  if (typeof module !== 'undefined' && module.exports) module.exports = api; else root.EGPReal = api;
})(typeof globalThis !== 'undefined' ? globalThis : this);
