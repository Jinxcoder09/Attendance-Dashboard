/* Tiny progress ring renderer */
function drawRing(el) {
    const pct = Math.max(0, Math.min(100, parseFloat(el.dataset.pct || '0')));
    const size = parseInt(el.dataset.size || '110', 10);
    const stroke = parseInt(el.dataset.stroke || '10', 10);
    const r = (size - stroke) / 2;
    const c = 2 * Math.PI * r;
    const offset = c * (1 - pct / 100);
    el.innerHTML = `
      <svg width="${size}" height="${size}">
        <defs>
          <linearGradient id="ringGrad" x1="0%" y1="0%" x2="100%" y2="100%">
            <stop offset="0%" stop-color="#7c5cff"/>
            <stop offset="60%" stop-color="#36e6c4"/>
            <stop offset="100%" stop-color="#ff7ab6"/>
          </linearGradient>
        </defs>
        <circle class="track" cx="${size/2}" cy="${size/2}" r="${r}" stroke-width="${stroke}"/>
        <circle class="fill"  cx="${size/2}" cy="${size/2}" r="${r}" stroke-width="${stroke}"
                stroke-dasharray="${c}" stroke-dashoffset="${offset}"/>
      </svg>
      <div class="label">
        <div>
          <div class="pct">${pct.toFixed(0)}%</div>
          <small>${el.dataset.caption || ''}</small>
        </div>
      </div>`;
}
document.querySelectorAll('.ring').forEach(drawRing);

/* Lightweight bar/line drawing without heavy deps */
function drawLine(canvas, points, opts = {}) {
    const ctx = canvas.getContext('2d');
    const dpr = window.devicePixelRatio || 1;
    const w = canvas.clientWidth, h = canvas.clientHeight;
    canvas.width = w * dpr; canvas.height = h * dpr;
    ctx.scale(dpr, dpr); ctx.clearRect(0, 0, w, h);
    if (!points.length) return;
    const pad = 28;
    const max = Math.max(1, ...points.map(p => p.v));
    const xStep = (w - pad*2) / Math.max(1, points.length - 1);
    // grid
    ctx.strokeStyle = 'rgba(255,255,255,0.06)';
    ctx.lineWidth = 1;
    for (let i = 0; i < 4; i++) {
        const y = pad + ((h - pad*2) / 3) * i;
        ctx.beginPath(); ctx.moveTo(pad, y); ctx.lineTo(w - pad, y); ctx.stroke();
    }
    // gradient
    const g = ctx.createLinearGradient(0, 0, w, 0);
    g.addColorStop(0, '#7c5cff'); g.addColorStop(1, '#36e6c4');
    // area
    ctx.beginPath();
    points.forEach((p, i) => {
        const x = pad + xStep * i;
        const y = h - pad - ((p.v / max) * (h - pad*2));
        if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    });
    const grad = ctx.createLinearGradient(0, 0, 0, h);
    grad.addColorStop(0, 'rgba(124,92,255,0.45)');
    grad.addColorStop(1, 'rgba(124,92,255,0)');
    const lastX = pad + xStep * (points.length - 1);
    ctx.lineTo(lastX, h - pad); ctx.lineTo(pad, h - pad); ctx.closePath();
    ctx.fillStyle = grad; ctx.fill();
    // line
    ctx.beginPath();
    points.forEach((p, i) => {
        const x = pad + xStep * i;
        const y = h - pad - ((p.v / max) * (h - pad*2));
        if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    });
    ctx.strokeStyle = g; ctx.lineWidth = 2.5; ctx.stroke();
    // points + labels
    ctx.fillStyle = '#eef1ff';
    ctx.font = '11px Inter, sans-serif';
    ctx.textAlign = 'center';
    points.forEach((p, i) => {
        const x = pad + xStep * i;
        const y = h - pad - ((p.v / max) * (h - pad*2));
        ctx.beginPath(); ctx.arc(x, y, 3.5, 0, Math.PI*2);
        ctx.fillStyle = '#36e6c4'; ctx.fill();
        ctx.fillStyle = 'rgba(170,177,214,0.8)';
        ctx.fillText(p.label, x, h - 8);
    });
}

function drawBars(canvas, items) {
    const ctx = canvas.getContext('2d');
    const dpr = window.devicePixelRatio || 1;
    const w = canvas.clientWidth, h = canvas.clientHeight;
    canvas.width = w * dpr; canvas.height = h * dpr;
    ctx.scale(dpr, dpr); ctx.clearRect(0, 0, w, h);
    if (!items.length) return;
    const pad = 36;
    const max = Math.max(1, ...items.map(i => i.value));
    const barW = (w - pad*2) / items.length * 0.6;
    const gap = (w - pad*2) / items.length;
    items.forEach((it, i) => {
        const x = pad + gap*i + (gap - barW)/2;
        const bh = (it.value / max) * (h - pad*2);
        const y = h - pad - bh;
        const grd = ctx.createLinearGradient(0, y, 0, y + bh);
        grd.addColorStop(0, '#7c5cff'); grd.addColorStop(1, 'rgba(54,230,196,0.7)');
        ctx.fillStyle = grd;
        const rr = 8;
        ctx.beginPath();
        ctx.moveTo(x+rr, y); ctx.lineTo(x+barW-rr, y);
        ctx.quadraticCurveTo(x+barW, y, x+barW, y+rr);
        ctx.lineTo(x+barW, y+bh); ctx.lineTo(x, y+bh);
        ctx.lineTo(x, y+rr); ctx.quadraticCurveTo(x, y, x+rr, y); ctx.closePath();
        ctx.fill();
        ctx.fillStyle = 'rgba(170,177,214,0.85)';
        ctx.font = '11px Inter, sans-serif'; ctx.textAlign = 'center';
        ctx.fillText(it.label, x + barW/2, h - 16);
        ctx.fillStyle = '#eef1ff'; ctx.font = '600 12px Inter, sans-serif';
        ctx.fillText(it.value, x + barW/2, y - 6);
    });
}

window.AP = { drawRing, drawLine, drawBars };

/* Lightweight device fingerprint (stable across visits, can't be obviously spoofed). */
async function getDeviceFingerprint() {
    try {
        const stored = localStorage.getItem('ap_device_fp');
        if (stored) return stored;
    } catch(e) {}
    const parts = [
        navigator.userAgent, navigator.language,
        screen.width + 'x' + screen.height + 'x' + screen.colorDepth,
        new Date().getTimezoneOffset(),
        navigator.hardwareConcurrency || 0,
        navigator.deviceMemory || 0,
    ];
    // Canvas fingerprint
    try {
        const c = document.createElement('canvas'); c.width = 220; c.height = 30;
        const cx = c.getContext('2d');
        cx.textBaseline = 'top'; cx.font = '14px Arial';
        cx.fillStyle = '#f60'; cx.fillRect(0, 0, 220, 30);
        cx.fillStyle = '#069'; cx.fillText('attendance-fp.' + Math.random().toString(36).slice(2,5), 2, 2);
        parts.push(c.toDataURL().slice(-100));
    } catch(e) {}
    const enc = new TextEncoder().encode(parts.join('|'));
    const buf = await crypto.subtle.digest('SHA-256', enc);
    const hex = Array.from(new Uint8Array(buf)).map(b => b.toString(16).padStart(2,'0')).join('');
    try { localStorage.setItem('ap_device_fp', hex); } catch(e) {}
    return hex;
}
window.getDeviceFingerprint = getDeviceFingerprint;
