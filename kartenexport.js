/* Kartenexport: PNG/PDF jeder Deutschlandkarte im einheitlichen Design (Vorlage bilder/kartenvorlage_design.png)
   10 × 12,5 Zoll bei 150 dpi = 1500 × 1875 px, dunkel, drei Titelzeilen, Karte mittig, Farbleiste unten, Quelle rechts unten.

   Benutzung auf einer Seite:
     KartenExport.anbinden(svgElement, () => ({
       titel: 'Tiefsttemperatur',                      // Zeile 1 (fett, groß)
       zeile2: 'Deutschland | 16. Dezember 2026 | DWD', // Zeile 2 (fett)
       zeile3: 'Lauge-MOS, 1 Tag Vorlauf',              // Zeile 3 (normal)
       legende: {titel: 'Temperatur [°C]', farben: ['#..', ...], marken: [[1,'−5'], [2,'0'], ...]},
                                                       // marken: [Kante, Text], Kante 0 = linker Rand … farben.length = rechter Rand,
                                                       // 0,5 = Mitte des ersten Felds (für Kategorien); schrift: Größe der Marken in pt (Standard 11)
       quelle: ['Datenquelle: …', '…', 'Visualisierung: JohnnyLauge.bsky.social'],  // optional, sonst DWD-Standard
       datei: 'tmin_2026-12-16',                       // Dateiname ohne Endung
       anpassen: svg => {}                             // optional: Kopie der Karte vor dem Zeichnen ändern (nur im hellen Modus)
   Im Dunkelmodus der Seite bleibt das Land im Grauton der Seite, im hellen Modus wird es #e3e3e3.
     }));
   Der Knopf „⤓“ erscheint oben rechts an der Karte und bietet PNG und PDF an. */
(function(){
  const B=1500, H=1875, PT=150/72;                      // 1 pt = 2,083 px
  const KARTE={x:220.5, y:172.5, w:1058, h:1439};       // links/rechts 14,7 %, oben 9,2 %, unten 14,0 %
  const FARBE={bg:'#12161b', text:'#f2f4f7', quelle:'#a9afb7', rahmen:'#aaafb6', land:'#e3e3e3', grenze:'#000000'};
  const SCHRIFT='Inter, "Segoe UI", system-ui, -apple-system, Roboto, Arial, sans-serif';
  const QUELLE=['Datenquelle: Deutscher Wetterdienst (DWD) · https://opendata.dwd.de/','Stationsmessungen · eigene Berechnung','Visualisierung: JohnnyLauge.bsky.social'];

  const stil=document.createElement('style');
  stil.textContent=`.kx-wrap{position:relative}
.kx-knopf{position:absolute;top:6px;right:6px;z-index:5;font:600 12px system-ui,sans-serif;padding:4px 8px;border-radius:6px;border:1px solid var(--line,#ccc);background:var(--bg,#fff);color:var(--fg,#222);cursor:pointer;opacity:.85}
.kx-knopf:hover{opacity:1}
.kx-menue{position:absolute;top:34px;right:6px;z-index:6;display:none;flex-direction:column;min-width:150px;border:1px solid var(--line,#ccc);border-radius:8px;background:var(--bg,#fff);box-shadow:0 4px 14px rgba(0,0,0,.25);overflow:hidden}
.kx-menue.auf{display:flex}
.kx-menue button{font:13px system-ui,sans-serif;text-align:left;padding:8px 12px;border:0;background:transparent;color:var(--fg,#222);cursor:pointer}
.kx-menue button:hover{background:var(--line,#eee)}`;
  document.head.appendChild(stil);

  // Karte (SVG) in ein Bild umwandeln: Bundesländer hellgrau mit schwarzen Grenzen 1 pt, Punkte mit schwarzem Rand 0,4 pt
  // Seite im Dunkelmodus? Dann bleibt das Land im Grauton der Seite und die Zahlen behalten ihre Bildschirmfarben (Johnnys Wunsch)
  function seiteDunkel(){ const m=(getComputedStyle(document.body).backgroundColor||'').match(/[\d.]+/g); if(!m) return false;
    const [r,g,b]=m.slice(0,3).map(Number); return 0.299*r+0.587*g+0.114*b<128; }
  function svgBild(svg, anpassen){
    const dunkel=seiteDunkel();
    // Ausschnitt = Umriss der Bundesländer (+ kleiner Rand), damit Deutschland die Kartenfläche füllt
    let vb=(svg.getAttribute('viewBox')||'0 0 627 820').split(/[\s,]+/).map(Number);
    const bl=[...svg.querySelectorAll('.bl')];
    if(bl.length){ let x0=1e9,y0=1e9,x1=-1e9,y1=-1e9;
      bl.forEach(p=>{ const b=p.getBBox(); x0=Math.min(x0,b.x); y0=Math.min(y0,b.y); x1=Math.max(x1,b.x+b.width); y1=Math.max(y1,b.y+b.height); });
      if(x1>x0&&y1>y0){ const r=8; vb=[x0-r,y0-r,x1-x0+2*r,y1-y0+2*r]; } }
    const s=Math.min(KARTE.w/vb[2], KARTE.h/vb[3]);           // px je SVG-Einheit
    const k=svg.cloneNode(true);
    k.setAttribute('viewBox', vb.map(v=>v.toFixed(2)).join(' '));
    k.setAttribute('xmlns','http://www.w3.org/2000/svg');
    k.removeAttribute('style'); k.removeAttribute('class');
    k.setAttribute('width', Math.round(vb[2]*s)); k.setAttribute('height', Math.round(vb[3]*s));
    // berechnete Farben der Originalknoten übernehmen (CSS-Variablen gibt es im Bild nicht)
    const orig=svg.querySelectorAll('*'), kop=k.querySelectorAll('*');
    orig.forEach((o,i)=>{ const c=kop[i], cs=getComputedStyle(o);
      if(o.tagName==='title'){ c.remove(); return; }
      if(cs.display==='none'||cs.visibility==='hidden'){ c.remove(); return; }
      for(const p of ['fill','stroke','stroke-width','opacity','fill-opacity','stroke-opacity','paint-order','stroke-linejoin','font-weight','font-size','font-family','text-anchor','font-variant-numeric'])
        c.style.setProperty(p, cs.getPropertyValue(p));
      c.removeAttribute('class'); });
    orig.forEach((o,i)=>{ const c=kop[i]; if(!c.isConnected&&c.parentNode===null) return;
      if(o.classList&&o.classList.contains('bl')){ if(!dunkel) c.style.fill=FARBE.land; c.style.stroke=FARBE.grenze; c.style.strokeWidth=(1*PT/s).toFixed(3); }
      else if(o.tagName==='circle'&&o.classList.contains('pt')){ c.setAttribute('r',(Math.sqrt(80)*PT/2/s).toFixed(2)); c.style.stroke='#000'; c.style.strokeWidth=(0.4*PT/s).toFixed(3); }
      else if(o.tagName==='text'){ c.style.fontFamily=SCHRIFT; } });
    if(anpassen&&!dunkel) anpassen(k, s);   // Umfärben fürs helle Land nur im hellen Modus
    const txt=new XMLSerializer().serializeToString(k);
    return new Promise((ok,nein)=>{ const img=new Image(); img.onload=()=>ok({img,w:vb[2]*s,h:vb[3]*s}); img.onerror=()=>nein(new Error('Karte ließ sich nicht umwandeln'));
      img.src='data:image/svg+xml;charset=utf-8,'+encodeURIComponent(txt); });
  }

  // Text so lange verkleinern, bis er in die Breite passt
  function passend(ctx, text, px, gewicht, maxB){ let g=px; do { ctx.font=`${gewicht} ${g}px ${SCHRIFT}`; g-=1; } while(ctx.measureText(text).width>maxB && g>8); }

  async function zeichnen(svg, o){
    const cv=document.createElement('canvas'); cv.width=B; cv.height=H; const ctx=cv.getContext('2d');
    ctx.fillStyle=FARBE.bg; ctx.fillRect(0,0,B,H);
    ctx.fillStyle=FARBE.text; ctx.textAlign='center'; ctx.textBaseline='top';
    // drei Titelzeilen (Oberkante 0,6 % / 3,9 % / 6,4 % der Bildhöhe)
    passend(ctx,o.titel||'',24.6*PT,700,B-80); ctx.fillText(o.titel||'',B/2,0.006*H);
    if(o.zeile2){ passend(ctx,o.zeile2,15.6*PT,700,B-80); ctx.fillText(o.zeile2,B/2,0.039*H); }
    if(o.zeile3){ passend(ctx,o.zeile3,12.7*PT,400,B-80); ctx.fillText(o.zeile3,B/2,0.064*H); }
    // Karte, in der Kartenfläche zentriert
    const {img,w,h}=await svgBild(svg,o.anpassen);
    ctx.drawImage(img, KARTE.x+(KARTE.w-w)/2, KARTE.y+(KARTE.h-h)/2, w, h);
    // Farbleiste: 80 % der Kartenbreite, 0,28 Zoll hoch, Unterkante 0,95 Zoll über dem Bildrand
    const L=o.legende;
    if(L&&L.farben&&L.farben.length){
      const bw=0.8*KARTE.w, bh=0.28*150, bx=KARTE.x+(KARTE.w-bw)/2, by=H-0.95*150-bh, n=L.farben.length, zw=bw/n;
      L.farben.forEach((f,i)=>{ ctx.fillStyle=f||FARBE.bg; ctx.fillRect(bx+i*zw, by, zw+0.6, bh); });
      ctx.strokeStyle=FARBE.rahmen; ctx.lineWidth=1.5; ctx.strokeRect(bx, by, bw, bh);
      ctx.beginPath(); for(let i=1;i<n;i++){ ctx.moveTo(bx+i*zw,by+bh); ctx.lineTo(bx+i*zw,by+bh+6); } ctx.stroke();
      ctx.fillStyle=FARBE.text; ctx.textAlign='center';
      ctx.font=`400 ${(L.schrift||11)*PT}px ${SCHRIFT}`; ctx.textBaseline='top';
      (L.marken||[]).forEach(([kante,t])=>ctx.fillText(String(t), bx+kante*zw, by+bh+8));
      if(L.titel){ passend(ctx,L.titel,12*PT,700,B-80); ctx.textBaseline='bottom'; ctx.fillText(L.titel, B/2, by-10); }
      if(L.links||L.rechts){ ctx.font=`400 ${9*PT}px ${SCHRIFT}`; ctx.fillStyle=FARBE.quelle; ctx.textBaseline='middle';
        if(L.links){ ctx.textAlign='right'; ctx.fillText(L.links, bx-12, by+bh/2); }
        if(L.rechts){ ctx.textAlign='left'; ctx.fillText(L.rechts, bx+bw+12, by+bh/2); } }
    }
    // Quelle: 9 pt, rechtsbündig am Bildrand (Johnny 18.12.: wie in seinen Grafiken), 0,08 Zoll Abstand zu Rand und Unterkante
    const q=o.quelle||QUELLE, lh=9*PT*1.25;
    ctx.font=`400 ${9*PT}px ${SCHRIFT}`; ctx.fillStyle=FARBE.quelle; ctx.textAlign='right'; ctx.textBaseline='bottom';
    q.forEach((z,i)=>ctx.fillText(z, B-0.08*150, H-0.08*150-(q.length-1-i)*lh));
    return cv;
  }

  // Minimales PDF (10 × 12,5 Zoll), Bild verlustfrei (Flate), sonst JPEG
  async function pdf(cv){
    const enc=new TextEncoder(); let bild, filter, w=cv.width, h=cv.height;
    if(typeof CompressionStream!=='undefined'){
      const px=cv.getContext('2d').getImageData(0,0,w,h).data, rgb=new Uint8Array(w*h*3);
      for(let i=0,j=0;i<px.length;i+=4){ rgb[j++]=px[i]; rgb[j++]=px[i+1]; rgb[j++]=px[i+2]; }
      bild=new Uint8Array(await new Response(new Blob([rgb]).stream().pipeThrough(new CompressionStream('deflate'))).arrayBuffer()); filter='FlateDecode';
    } else { bild=new Uint8Array(await (await new Promise(r=>cv.toBlob(r,'image/jpeg',0.95))).arrayBuffer()); filter='DCTDecode'; }
    const PW=720, PH=900, inhalt=`q ${PW} 0 0 ${PH} 0 0 cm /Im0 Do Q`;
    const teile=[], off=[]; let len=0; const add=x=>{ const b=typeof x==='string'?enc.encode(x):x; teile.push(b); len+=b.length; };
    add('%PDF-1.4\n%\xE2\xE3\xCF\xD3\n');
    const obj=(n,kopf,strom)=>{ off[n]=len; add(`${n} 0 obj\n${kopf}\n`); if(strom){ add('stream\n'); add(strom); add('\nendstream\n'); } add('endobj\n'); };
    obj(1,'<< /Type /Catalog /Pages 2 0 R >>');
    obj(2,'<< /Type /Pages /Kids [3 0 R] /Count 1 >>');
    obj(3,`<< /Type /Page /Parent 2 0 R /MediaBox [0 0 ${PW} ${PH}] /Resources << /XObject << /Im0 4 0 R >> >> /Contents 5 0 R >>`);
    obj(4,`<< /Type /XObject /Subtype /Image /Width ${w} /Height ${h} /ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /${filter} /Length ${bild.length} >>`, bild);
    obj(5,`<< /Length ${inhalt.length} >>`, inhalt);
    const xref=len;
    add(`xref\n0 6\n0000000000 65535 f \n${[1,2,3,4,5].map(n=>String(off[n]).padStart(10,'0')+' 00000 n \n').join('')}trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n${xref}\n%%EOF\n`);
    return new Blob(teile,{type:'application/pdf'});
  }

  function laden(blob, name){ const a=document.createElement('a'); a.href=URL.createObjectURL(blob); a.download=name;
    document.body.appendChild(a); a.click(); setTimeout(()=>{URL.revokeObjectURL(a.href); a.remove();},2000); }

  const sauber=s=>String(s||'karte').replace(/[^\wäöüÄÖÜß.-]+/g,'_').replace(/_+/g,'_').replace(/^_|_$/g,'');

  async function exportieren(svg, optionen, art){
    const o=optionen(); const cv=await zeichnen(svg,o), name=sauber(o.datei);
    if(art==='png'){ laden(await new Promise(r=>cv.toBlob(r,'image/png')), name+'.png'); }
    else laden(await pdf(cv), name+'.pdf');
  }

  function anbinden(svg, optionen){
    const huelle=svg.parentElement; huelle.classList.add('kx-wrap');
    const knopf=document.createElement('button'); knopf.type='button'; knopf.className='kx-knopf'; knopf.textContent='⤓ Download'; knopf.title='Karte als PNG oder PDF herunterladen';
    const menue=document.createElement('div'); menue.className='kx-menue';
    [['png','PNG (1500 × 1875 px)'],['pdf','PDF (10 × 12,5 Zoll)']].forEach(([art,t])=>{ const b=document.createElement('button'); b.type='button'; b.textContent=t;
      b.onclick=async e=>{ e.stopPropagation(); menue.classList.remove('auf'); const alt=knopf.textContent; knopf.textContent='… erstelle';
        try{ await exportieren(svg, optionen, art); } catch(err){ alert('Export fehlgeschlagen: '+err.message); } finally { knopf.textContent=alt; } };
      menue.appendChild(b); });
    knopf.onclick=e=>{ e.stopPropagation(); menue.classList.toggle('auf'); };
    document.addEventListener('click',()=>menue.classList.remove('auf'));
    huelle.appendChild(knopf); huelle.appendChild(menue);
  }

  window.KartenExport={anbinden, zeichnen, pdf, QUELLE};
})();
