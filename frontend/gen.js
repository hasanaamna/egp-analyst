/* VDT EGP shared helpers: tool profiles, channel naming, bench calibration parsing. No run data and no demo data. */
(function (root) {
  const rad = d => d * Math.PI / 180;
  const adiff = (a, b) => ((a - b) % 360 + 540) % 360 - 180;

  /* Tool profiles: the only place tool size lives. Add a size by adding a line. Tool settings only: no run data.
     26 in: 48 Hall channels on 3 flapper MCUs (16 each = 4 flappers x 4 Halls). Sample rate 1,500/s is a working
     value: change it here (or in the top bar) if the tool sheet says otherwise. */
  const PROFILES = {
    '26': { key: '26', label: '26 in tool', od: 660.4, wt: 9.2, n: 48, odo: 4, wheelIn: 2, cpr: 1024, armMax: 70, serial: 'EGP26-001',
            flappers: 12, hallPerFlapper: 4, mcus: 3, rate: 1500, calBoreMm: 660 }
  };
  for (const p of Object.values(PROFILES)) {
    p.wheelCirc = Math.PI * p.wheelIn * 25.4;          // mm per wheel turn
    p.ppm = p.cpr / (p.wheelCirc / 1000);              // pulses per metre
    p.armLen = Math.round(0.3 * p.od);                 // mm, pivot to wheel
    p.maxPush = 5 * Math.ceil(0.1 * p.od / 5);         // bench range, mm
  }

  /* Real bench calibration of the 26 in tool (reference/calibration_26_inch.csv): plates A to L, bore 660 to 605 mm,
     arm pushed 0 to 55 mm. 30 Hall channels named F<flapper>H<hall>. null = no reading on the bench. */
  const CAL26 = {
    source: 'calibration_26_inch.csv', plates: 'ABCDEFGHIJKL'.split(''),
    diameter: [660, 655, 650, 645, 640, 635, 630, 625, 620, 615, 610, 605], depth: [0, 5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 55],
    ch: {}
  };
  `F1H1,1418,4264,6095,11656,16242,19330,24736,29667,33184,37459,43041,43773
F1H2,1413,1856,5192,10459,14946,17943,22157,25651,29026,33078,35310,39066
F1H3,1384,1681,1971,6654,11211,13523,17309,21121,24900,29010,32308,35966
F1H4,1415,1,5883,8916,11230,15290,20750,24734,30759,37281,41027,41643
F2H1,1412,1624,6460,10881,15324,19711,22643,26490,30452,34218,37963,41567
F2H2,1381,1724,3279,7565,11768,15889,19555,23485,27057,31010,33740,38069
F2H3,1448,1524,4808,9319,12113,15815,20676,24909,27554,32592,36344,40194
F2H4,1364,1874,8426,12989,17229,19231,21431,25289,28775,36669,41717,46471
F3H1,1481,1984,2035,7228,9352,13906,18280,22680,26882,30877,35212,39211
F3H2,1401,3624,4045,12490,16109,21197,24235,30608,34256,38018,42754,46089
F5H1,1413,1791,9097,15915,18971,20817,23917,26761,28781,32850,34781,38871
F5H2,1395,7511,9621,13825,15709,19502,23388,26765,30310,33744,37160,40672
F5H3,1361,2123,4329,4879,7312,12839,18570,21673,25993,30122,32597,36567
F5H4,1380,5218,19376,15754,19500,24189,28478,32545,36686,40717,44989,47339
F6H1,1422,4261,4171,4504,6452,14282,15203,18218,21081,30581,31674,33895
F6H2,1448,2485,1651,7976,12019,15884,18383,23500,26125,30942,34796,38643
F6H3,1419,2853,7311,11692,16010,20254,24205,28279,32377,35964,39497,43325
F6H4,1381,3895,4336,11538,16336,21244,25731,29924,34300,38591,42470,43324
F7H1,1367,1794,7046,13955,18526,18825,24570,29897,31271,35871,39974,42782
F7H2,1372,1886,7087,12895,17562,19725,21889,25881,29987,33801,34500,36841
F9H1,1351,1786,6571,13355,19818,26056,32147,38817,44739,50859,57146,61208
F9H2,1365,4931,6995,13971,21065,27602,30460,34919,40540,47689,53760,65183
F9H3,1348,11522,18547,25138,31185,37286,43565,49815,54952,60361,63670,64720
F9H4,,9831,11422,16891,21795,29895,32895,45991,48091,54891,60500,63480
F10H1,1246,11812,19510,21851,31050,36891,47891,54851,60350,61812,63751,64812
F10H2,1386,9516,12815,17915,21721,26971,28175,32816,35718,38195,41150,49511
F10H3,1217,10521,12851,19521,21891,32685,45891,54791,60150,63811,64371,64311
F10H4,1369,9931,11511,16911,22890,28561,31891,46880,55800,62541,63816,64500
F11H1,1338,8312,12181,17919,24895,31230,37400,43398,55682,61184,64583,65336
F11H2,1305,343,13281,15768,20689,27763,33736,39493,45961,52458,59515,62956`.split('\n').forEach(l => { const p = l.split(','); CAL26.ch[p[0]] = p.slice(1).map(v => v === '' ? null : +v); });

  /* Channel naming of the real 26 in files: SENSORn sits on flapper ceil(n/4), Hall ((n-1) mod 4)+1, so SENSOR1..4 = F1H1..F1H4,
     SENSOR17 = F5H1, SENSOR33 = F9H1. Checked against the bench plate A counts (rest values agree within a few counts). */
  const chanName = (n, hpf = 4) => `F${Math.ceil(n / hpf)}H${(n - 1) % hpf + 1}`;

  /* Parse a calibration CSV in the bench format (S_NO,ID,Diameter,Depth,F1H1,...). Returns the same shape as CAL26. */
  function parseCal(text, source) {
    const L = text.replace(/^\uFEFF/, '').split(/\r?\n/).filter(l => l.trim()), h = L[0].split(',').map(s => s.trim());
    const iD = h.findIndex(c => /^depth/i.test(c)), iDi = h.findIndex(c => /^diam/i.test(c)), iId = h.findIndex(c => /^id$/i.test(c));
    const out = { source: source || 'calibration file', plates: [], diameter: [], depth: [], ch: {} };
    const chans = h.map((c, i) => [c, i]).filter(([c, i]) => i !== iD && i !== iDi && i !== iId && !/^s_?no$/i.test(c));
    chans.forEach(([c]) => out.ch[c] = []);
    for (const l of L.slice(1)) {
      const p = l.split(',');
      out.depth.push(+p[iD]); out.diameter.push(iDi >= 0 ? +p[iDi] : null); out.plates.push(iId >= 0 ? p[iId] : '');
      chans.forEach(([c, i]) => { const v = (p[i] || '').trim(); out.ch[c].push(v === '' || /null/i.test(v) ? null : +v); });
    }
    return out;
  }
  /* Usable curve for one channel: bench points in depth order, dropping blanks and any point that does not rise
     above the last kept one (for example F1H4 plate B = 1). Returns { d: depths, c: counts, dropped }. */
  function calCurve(cal, name) {
    const raw = cal.ch[name]; if (!raw) return null;
    const d = [], c = [], dropped = [];
    raw.forEach((v, j) => { if (v == null) { dropped.push(cal.plates[j] + ' blank'); return; } if (c.length && v <= c[c.length - 1]) { dropped.push(`${cal.plates[j]} (${v})`); return; } d.push(cal.depth[j]); c.push(v); });
    return d.length >= 2 ? { d, c, dropped } : null;
  }

  const api = { PROFILES, rad, adiff, CAL26, chanName, parseCal, calCurve };
  if (typeof module !== 'undefined' && module.exports) module.exports = api; else root.EGPGen = api;
})(typeof globalThis !== 'undefined' ? globalThis : this);
