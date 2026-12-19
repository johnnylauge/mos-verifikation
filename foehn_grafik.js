/* Föhn-Grafik für die Vorhersageseite: zwei Vortage, heute und drei Prognosetage, stündlich.
   Daten: d/foehn.json aus sammle_foehn.py
     {erstellt, modell, zeiten:[ISO UTC], jetzt, dp:{name:[hPa]}, wind700:{ort:{ff:[kn],dd:[°]}}, index:[0..3]}
   Oben Föhnindex als Band, Mitte Druckunterschied Süd minus Nord, unten 700-hPa-Wind über dem Alpenhauptkamm.
   FoehnGrafik.zeichne(element, daten) */
(function(){
  const NS = 'http://www.w3.org/2000/svg';
  const FARBEN = ['var(--fs1,#338ced)', 'var(--fs2,#e76624)', 'var(--fs3,#00a888)'];
  const F850 = 'var(--fs5,#e24d8b)', F700 = 'var(--fs4,#d28e05)';
  // Föhnindex 0 kein, 1 schwach gelb, 2 mäßig orange, 3 stark rot (Johnny 19.12.)
  const STUFE = ['transparent', '#f2c94c', '#e76624', '#d63a3a'];
  const STUFE_TEXT = ['kein Föhn', 'schwach', 'mäßig', 'stark'];
  const WT = ['So', 'Mo', 'Di', 'Mi', 'Do', 'Fr', 'Sa'];
  const f = v => Math.round(v * 10) / 10;
  const el = (n, a, kinder) => { const e = document.createElementNS(NS, n); for (const k in a) e.setAttribute(k, a[k]); if (kinder) e.textContent = kinder; return e; };
  const ortzeit = iso => new Date(iso + (iso.endsWith('Z') ? '' : 'Z'));
  const bln = d => new Date(d.toLocaleString('en-US', { timeZone: 'Europe/Berlin' }));
  const zahl = (v, n = 1) => v == null ? '–' : v.toFixed(n).replace('.', ',').replace('-', '−');

  function fieder(x, y, ff, dd) {
    // meteorologische Windfieder (kn), Schaft zeigt woher der Wind kommt
    // ff in km/h, gezeichnet wird wie üblich in Knoten (kurzer Strich 5 kn, langer 10 kn, Wimpel 50 kn)
    ff = ff / 1.852;
    const g = el('g', { transform: `translate(${f(x)},${f(y)}) rotate(${f(dd)})`, class: 'fg-fieder' });
    if (ff < 2.5) { g.appendChild(el('circle', { cx: 0, cy: 0, r: 3, fill: 'none' })); return g; }
    const L = 17; g.appendChild(el('line', { x1: 0, y1: 0, x2: 0, y2: -L }));
    g.appendChild(el('circle', { cx: 0, cy: 0, r: 1.9, class: 'fg-punkt' }));
    let r = Math.round(ff / 5) * 5, pos = -L;
    while (r >= 50) { g.appendChild(el('path', { d: `M0 ${pos} L8 ${pos + 2.5} L0 ${pos + 5} Z`, class: 'fg-wimpel' })); pos += 6.5; r -= 50; }
    while (r >= 10) { g.appendChild(el('line', { x1: 0, y1: pos, x2: 8, y2: pos - 3 })); pos += 3.5; r -= 10; }
    if (r >= 5) { if (pos === -L) pos += 3.5; g.appendChild(el('line', { x1: 0, y1: pos, x2: 4.5, y2: pos - 1.5 })); }
    return g;
  }

  function zeichne(wurzel, D) {
    wurzel.innerHTML = '';
    const zt = D.zeiten.map(ortzeit), n = zt.length;
    const B = Math.max(620, Math.min(1100, wurzel.clientWidth || 900));
    const L = 46, R = 18, oben = 26, hIdx = 18, gap = 34, hDp = 190, hW = 210, unten = 34;
    const yIdx = oben, yDp = yIdx + hIdx + gap, yW = yDp + hDp + gap, H = yW + hW + unten;
    const x = i => L + (B - L - R) * i / (n - 1);
    const svg = el('svg', { viewBox: `0 0 ${B} ${H}`, width: B, height: H, class: 'fg-svg', role: 'img',
      'aria-label': 'Föhnindex, Druckunterschied über die Alpen und 700-hPa-Wind, stündlich' });
    wurzel.appendChild(svg);
    const jetzt = D.jetzt ? ortzeit(D.jetzt) : new Date();
    const iJ = Math.max(0, Math.min(n - 1, (jetzt - zt[0]) / 36e5));

    // Vergangenheit hinterlegen, Tagesgrenzen (Berliner Zeit) und Tagesnamen
    svg.appendChild(el('rect', { x: L, y: yIdx, width: f(x(iJ) - L), height: yW + hW - yIdx, class: 'fg-vorbei' }));
    for (let i = 0; i < n; i++) {
      const b = bln(zt[i]);
      if (b.getHours() === 0) svg.appendChild(el('line', { x1: f(x(i)), x2: f(x(i)), y1: yIdx, y2: yW + hW, class: 'fg-tag' }));
      if (b.getHours() === 12) {
        svg.appendChild(el('text', { x: f(x(i)), y: oben - 10, 'text-anchor': 'middle', class: 'fg-tagname' }, `${WT[b.getDay()]} ${b.getDate()}.${b.getMonth() + 1}.`));
        svg.appendChild(el('text', { x: f(x(i)), y: H - 12, 'text-anchor': 'middle', class: 'fg-ax' }, '12 Uhr'));
      }
    }
    svg.appendChild(el('line', { x1: f(x(iJ)), x2: f(x(iJ)), y1: yIdx - 4, y2: yW + hW, class: 'fg-jetzt' }));
    svg.appendChild(el('text', { x: f(x(iJ)) + 4, y: yIdx + hIdx + 13, class: 'fg-ax' }, 'jetzt'));

    // Föhnindex-Band
    svg.appendChild(el('text', { x: L - 6, y: yIdx + 13, 'text-anchor': 'end', class: 'fg-ax' }, 'Index'));
    svg.appendChild(el('rect', { x: L, y: yIdx, width: B - L - R, height: hIdx, class: 'fg-indexgrund' }));
    const w = (B - L - R) / (n - 1);
    D.index.forEach((s, i) => { if (s > 0) svg.appendChild(el('rect', { x: f(x(i) - w / 2), y: yIdx, width: f(w + 0.3), height: hIdx, fill: STUFE[s] })); });

    // Druckunterschied
    const namen = Object.keys(D.dp);
    let werte = namen.flatMap(k => D.dp[k]).filter(v => v != null);
    let lo = Math.min(-4, Math.floor(Math.min(...werte) / 2) * 2), hi = Math.max(12, Math.ceil(Math.max(...werte) / 2) * 2);
    const yd = v => yDp + hDp * (hi - v) / (hi - lo);
    for (let v = lo; v <= hi; v += 2) {
      svg.appendChild(el('line', { x1: L, x2: B - R, y1: f(yd(v)), y2: f(yd(v)), class: v === 0 ? 'fg-null' : 'fg-gitter' }));
      svg.appendChild(el('text', { x: L - 6, y: f(yd(v)) + 3.5, 'text-anchor': 'end', class: 'fg-ax' }, zahl(v, 0)));
    }
    // Schwellen in den Farben der Indexstufen (Johnny 19.12.)
    [[8, 'Föhn bis in die Alpentäler', STUFE[2]], [10, 'Föhn bis ins Alpenvorland', STUFE[3]]].forEach(([v, t, c]) => {
      if (v > hi) return;
      svg.appendChild(el('line', { x1: L, x2: B - R, y1: f(yd(v)), y2: f(yd(v)), class: 'fg-schwelle', stroke: c }));
      svg.appendChild(el('text', { x: B - R - 4, y: f(yd(v)) - 4, 'text-anchor': 'end', class: 'fg-schwtext', fill: c }, t));
    });
    svg.appendChild(el('text', { x: L, y: yDp - 8, class: 'fg-titel' }, 'Druckunterschied Süd minus Nord (hPa, auf Meereshöhe)'));
    namen.forEach((k, j) => {
      let d = '', an = false;
      D.dp[k].forEach((v, i) => { if (v == null) { an = false; return; } d += (an ? 'L' : 'M') + f(x(i)) + ' ' + f(yd(v)); an = true; });
      svg.appendChild(el('path', { d, fill: 'none', stroke: FARBEN[j], 'stroke-width': 2, 'stroke-linejoin': 'round' }));
    });

    // Wind in km/h (ältere Dateien in Knoten): 700 hPa über dem Hauptkamm, 850 hPa am Alpenrand
    const kmh = D.einheit === 'km/h' ? 1 : 1.852;
    const reihe = W => W && { ff: W.ff.map(v => v == null ? null : v * kmh), dd: W.dd };
    const ort = Object.keys(D.wind700)[0], W = reihe(D.wind700[ort]);
    const ort8 = D.wind850 ? Object.keys(D.wind850)[0] : null, W8 = ort8 ? reihe(D.wind850[ort8]) : null;
    const suedanteil = R => R.ff.map((ff, i) => ff == null || R.dd[i] == null ? null : -ff * Math.cos(R.dd[i] * Math.PI / 180));
    const sued = suedanteil(W), sued8 = W8 ? suedanteil(W8) : null;
    const alleS = sued.concat(sued8 || []).filter(v => v != null);
    const wmax = Math.max(60, Math.ceil(Math.max(...alleS) / 20) * 20);
    const wlo = Math.min(0, Math.floor(Math.min(...alleS) / 20) * 20);
    const kopf = W8 ? 92 : 50;
    const yw = v => yW + kopf + (hW - kopf) * (wmax - v) / (wmax - wlo);
    svg.appendChild(el('text', { x: L, y: yW - 8, class: 'fg-titel' }, 'Südanteil des Windes in km/h' + (W8 ? ` (700 hPa über dem ${ort}, 850 hPa über ${ort8})` : ` in 700 hPa über dem ${ort}`)));
    for (let v = wlo; v <= wmax; v += 20) {
      svg.appendChild(el('line', { x1: L, x2: B - R, y1: f(yw(v)), y2: f(yw(v)), class: v === 0 ? 'fg-null' : 'fg-gitter' }));
      svg.appendChild(el('text', { x: L - 6, y: f(yw(v)) + 3.5, 'text-anchor': 'end', class: 'fg-ax' }, zahl(v, 0)));
    }
    let d = 'M' + f(x(0)) + ' ' + f(yw(0)), dl = '';
    sued.forEach((v, i) => { if (v != null) { d += 'L' + f(x(i)) + ' ' + f(yw(Math.max(0, v))); dl += (dl ? 'L' : 'M') + f(x(i)) + ' ' + f(yw(v)); } });
    d += 'L' + f(x(n - 1)) + ' ' + f(yw(0)) + 'Z';
    svg.appendChild(el('path', { d, class: 'fg-flaeche' }));
    svg.appendChild(el('path', { d: dl, fill: 'none', stroke: F700, 'stroke-width': 2 }));
    if (sued8) {
      let d8 = ''; sued8.forEach((v, i) => { if (v != null) d8 += (d8 ? 'L' : 'M') + f(x(i)) + ' ' + f(yw(v)); });
      svg.appendChild(el('path', { d: d8, fill: 'none', stroke: F850, 'stroke-width': 2 }));
    }
    // Windfiedern alle 6 h, je Höhe eine Reihe
    // dünne Linie durch die Drehpunkte in Schriftfarbe (Johnny 19.12.)
    const fiedern = (Q, y, farbe) => {
      svg.appendChild(el('line', { x1: L, x2: B - R, y1: y, y2: y, class: 'fg-fiederlinie' }));
      for (let i = 0; i < n; i++) if (bln(zt[i]).getHours() % 6 === 0 && Q.ff[i] != null) svg.appendChild(fieder(x(i), y, Q.ff[i], Q.dd[i]));
    };
    fiedern(W, yW + 20, F700);
    if (W8) fiedern(W8, yW + 56, F850);

    // Legende
    const leg = document.createElement('div'); leg.className = 'fg-leg';
    leg.innerHTML = namen.map((k, j) => `<span><i style="background:${FARBEN[j]}"></i>${k}</span>`).join('') +
      '<span class="fg-sep"></span>' + `<span><i style="background:${F700}"></i>Wind 700 hPa</span>` + (W8 ? `<span><i style="background:${F850}"></i>Wind 850 hPa</span>` : '') +
      '<span class="fg-sep"></span>' + [1, 2, 3].map(s => `<span><b style="background:${STUFE[s]}"></b>Föhn ${STUFE_TEXT[s]}</span>`).join('');
    wurzel.appendChild(leg);
    const q = document.createElement('div'); q.className = 'fg-quelle';
    q.textContent = `Modell ${D.modell}, Abruf ${bln(ortzeit(D.erstellt)).toLocaleString('de-DE', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' })} Uhr. Vor „jetzt“ kurzfristige Läufe, danach Prognose. Windfiedern in Knoten. Schwellen sind Richtwerte.`;
    wurzel.appendChild(q);

    // Mouseover: Fadenkreuz mit allen Werten der Stunde
    const kreuz = el('line', { y1: yIdx, y2: yW + hW, class: 'fg-kreuz', visibility: 'hidden' }); svg.appendChild(kreuz);
    const tip = document.createElement('div'); tip.className = 'fg-tip'; wurzel.style.position = 'relative'; wurzel.appendChild(tip);
    const treffer = el('rect', { x: L, y: yIdx, width: B - L - R, height: yW + hW - yIdx, fill: 'transparent' }); svg.appendChild(treffer);
    treffer.addEventListener('mousemove', e => {
      const p = svg.getBoundingClientRect(), sx = (e.clientX - p.left) * B / p.width;
      const i = Math.max(0, Math.min(n - 1, Math.round((sx - L) / (B - L - R) * (n - 1))));
      kreuz.setAttribute('x1', f(x(i))); kreuz.setAttribute('x2', f(x(i))); kreuz.setAttribute('visibility', 'visible');
      const b = bln(zt[i]);
      tip.innerHTML = `<b>${WT[b.getDay()]} ${b.getDate()}.${b.getMonth() + 1}., ${b.getHours()} Uhr</b><br>` +
        namen.map((k, j) => `<i style="background:${FARBEN[j]}"></i>${k}: ${zahl(D.dp[k][i])} hPa`).join('<br>') +
        `<br>700 hPa ${ort}: ${W.dd[i] == null ? '–' : Math.round(W.dd[i]) + '°'} / ${zahl(W.ff[i], 0)} km/h` +
        (W8 ? `<br>850 hPa ${ort8}: ${W8.dd[i] == null ? '–' : Math.round(W8.dd[i]) + '°'} / ${zahl(W8.ff[i], 0)} km/h` : '') +
        `<br>Föhnindex: ${STUFE_TEXT[D.index[i]]}`;
      tip.style.display = 'block';
      const px = x(i) * p.width / B; tip.style.left = (px > p.width * 0.6 ? px - tip.offsetWidth - 12 : px + 12) + 'px'; tip.style.top = '30px';
    });
    treffer.addEventListener('mouseleave', () => { kreuz.setAttribute('visibility', 'hidden'); tip.style.display = 'none'; });
  }

  const css = `.fg-svg{max-width:100%;height:auto;font-family:system-ui,-apple-system,"Segoe UI",sans-serif}
.fg-ax{font-size:10px;fill:var(--fg2,#9c9c9c);font-variant-numeric:tabular-nums}
.fg-tagname{font-size:12px;fill:var(--fg,#efefef);font-weight:600}
.fg-titel{font-size:12px;fill:var(--fg,#efefef)}
.fg-gitter{stroke:var(--line,#3a3a3a);stroke-width:1}
.fg-null{stroke:var(--fg2,#9c9c9c);stroke-width:1}
.fg-tag{stroke:var(--fg2,#9c9c9c);stroke-width:1;stroke-dasharray:2 3;opacity:.6}
.fg-vorbei{fill:var(--fg2,#9c9c9c);opacity:.08}
.fg-jetzt{stroke:var(--fg,#efefef);stroke-width:1.5}
.fg-schwelle{stroke-width:1.2;stroke-dasharray:6 4}
.fg-schwtext{font-size:10.5px;font-weight:600}
.fg-indexgrund{fill:none;stroke:var(--line,#3a3a3a)}
.fg-flaeche{fill:#d28e05;opacity:.18}
.fg-fieder line,.fg-fieder circle{stroke:var(--fg,#efefef);stroke-width:1.3}
.fg-fieder .fg-wimpel,.fg-fieder .fg-punkt{fill:var(--fg,#efefef)}
.fg-fieder .fg-punkt{stroke:none}
.fg-fiederlinie{stroke:var(--fg,#efefef);stroke-width:1;opacity:.85}
.fg-kreuz{stroke:var(--fg,#efefef);stroke-width:1;opacity:.5}
.fg-leg{display:flex;flex-wrap:wrap;gap:6px 16px;font-size:12px;color:var(--fg2,#9c9c9c);margin:4px 0 2px 46px}
.fg-leg span{display:flex;align-items:center;gap:6px}.fg-leg i{width:16px;height:2.5px;border-radius:2px}
.fg-leg b{width:14px;height:10px;border-radius:2px}.fg-sep{width:8px}
.fg-quelle{font-size:11px;color:var(--fg2,#9c9c9c);margin-left:46px}
.fg-tip{display:none;position:absolute;pointer-events:none;background:var(--card,#202020);color:var(--fg,#efefef);border:1px solid var(--line,#3a3a3a);border-radius:6px;padding:6px 9px;font-size:12px;line-height:1.5;white-space:nowrap}
.fg-tip i{display:inline-block;width:10px;height:2.5px;margin-right:5px;vertical-align:middle}`;
  const st = document.createElement('style'); st.textContent = css; document.head.appendChild(st);
  window.FoehnGrafik = { zeichne };
})();
