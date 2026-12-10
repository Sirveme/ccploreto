/**
 * ══════════════════════════════════════════════════════════════
 * CAJA.JS — Sistema de Caja CCPL
 * ══════════════════════════════════════════════════════════════
 * Extraído de caja.html para mejorar mantenibilidad y cache.
 * v7 — Responsive + separación de archivos
 */

/* ══════════════════════════════════════════════════
   ESTADO GLOBAL
   ══════════════════════════════════════════════════ */
const API = '/api/caja';
let colActual = null, deudasDisp = [], conceptosDisp = [];
let catActiva = null, carrito = [], metodo = 'efectivo', tipoComp = '03', formaPago = 'contado';
let tabAct = 'deudas', sesion = null, totalEsperado = 0;
let pdfPollTimer = null, lastPaymentId = null, lastCompNumero = null, lastCompPdfUrl = null;
let ultimaSesionCerrada = null;

// Métodos que requieren N° de operación obligatorio
const METODOS_REQ_REF = ['yape', 'plin', 'transferencia', 'tarjeta'];

/* ══════════════════════════════════════════════════
   MODALES CUSTOM (reemplaza alert/confirm/prompt)
   ══════════════════════════════════════════════════ */
const cajaModal = {
  // Modal con input numérico — reemplaza prompt()
  monto(titulo, valorDefault, cb) {
    const overlay = document.createElement('div');
    overlay.style.cssText = `position:fixed;inset:0;background:rgba(0,0,0,.7);
      z-index:9999;display:flex;align-items:center;justify-content:center`;
    overlay.innerHTML = `
      <div style="background:#1e293b;border:1px solid rgba(255,255,255,.12);
                  border-radius:16px;padding:24px;width:min(340px,90vw);
                  box-shadow:0 20px 60px rgba(0,0,0,.5)">
        <div style="font-size:15px;font-weight:700;color:#f1f5f9;
                    margin-bottom:16px">${titulo}</div>
        <input id="caja-modal-input" type="number" min="0" step="0.01"
               value="${valorDefault || ''}"
               style="width:100%;padding:10px 14px;border-radius:10px;
                      border:1px solid rgba(255,255,255,.2);
                      background:rgba(255,255,255,.06);
                      color:#f1f5f9;font-size:16px;
                      font-family:JetBrains Mono,monospace;
                      outline:none;box-sizing:border-box"
               placeholder="0.00">
        <div style="display:flex;gap:10px;margin-top:16px">
          <button id="caja-modal-cancel"
                  style="flex:1;padding:10px;border-radius:10px;
                         border:1px solid rgba(255,255,255,.15);
                         background:transparent;color:#94a3b8;cursor:pointer;
                         font-family:inherit">
            Cancelar
          </button>
          <button id="caja-modal-ok"
                  style="flex:1;padding:10px;border-radius:10px;
                         border:none;background:linear-gradient(135deg,#10b981,#059669);
                         color:#fff;font-weight:700;cursor:pointer;
                         font-family:inherit">
            Confirmar
          </button>
        </div>
      </div>`;
    document.body.appendChild(overlay);
    const inp = overlay.querySelector('#caja-modal-input');
    const close = (val) => { overlay.remove(); cb(val); };
    inp.focus(); inp.select();
    inp.addEventListener('keydown', e => {
      if (e.key === 'Enter')  close(parseFloat(inp.value));
      if (e.key === 'Escape') close(null);
    });
    overlay.querySelector('#caja-modal-ok').onclick     = () => close(parseFloat(inp.value));
    overlay.querySelector('#caja-modal-cancel').onclick = () => close(null);
  },

  // Modal de confirmación — reemplaza confirm()
  confirmar(mensaje, labelOk, cb, peligroso = false) {
    const overlay = document.createElement('div');
    overlay.style.cssText = `position:fixed;inset:0;background:rgba(0,0,0,.7);
      z-index:9999;display:flex;align-items:center;justify-content:center`;
    const colorOk = peligroso
      ? 'background:linear-gradient(135deg,#ef4444,#dc2626)'
      : 'background:linear-gradient(135deg,#10b981,#059669)';
    overlay.innerHTML = `
      <div style="background:#1e293b;border:1px solid rgba(255,255,255,.12);
                  border-radius:16px;padding:24px;width:min(380px,90vw);
                  box-shadow:0 20px 60px rgba(0,0,0,.5)">
        <div style="font-size:14px;color:#cbd5e1;line-height:1.6;
                    margin-bottom:20px;white-space:pre-line">${mensaje}</div>
        <div style="display:flex;gap:10px">
          <button id="caja-modal-cancel"
                  style="flex:1;padding:10px;border-radius:10px;
                         border:1px solid rgba(255,255,255,.15);
                         background:transparent;color:#94a3b8;cursor:pointer;
                         font-family:inherit">
            Cancelar
          </button>
          <button id="caja-modal-ok"
                  style="flex:1;padding:10px;border-radius:10px;border:none;
                         ${colorOk};color:#fff;font-weight:700;cursor:pointer;
                         font-family:inherit">
            ${labelOk}
          </button>
        </div>
      </div>`;
    document.body.appendChild(overlay);
    const close = (val) => { overlay.remove(); cb(val); };
    overlay.querySelector('#caja-modal-ok').onclick     = () => close(true);
    overlay.querySelector('#caja-modal-cancel').onclick = () => close(false);
    overlay.addEventListener('keydown', e => {
      if (e.key === 'Escape') close(false);
    });
  },

  // Modal lista — reemplaza prompt() para selección de sesiones
  lista(titulo, items, cb) {
    const overlay = document.createElement('div');
    overlay.style.cssText = `position:fixed;inset:0;background:rgba(0,0,0,.7);
      z-index:9999;display:flex;align-items:center;justify-content:center`;
    const filas = items.map((it, i) => `
      <div class="caja-modal-item" data-val="${it.value}"
           style="padding:10px 14px;border-radius:8px;cursor:pointer;
                  border:1px solid rgba(255,255,255,.07);margin-bottom:6px;
                  font-size:13px;color:#e2e8f0;
                  transition:background .15s">
        <span style="color:#10b981;font-weight:700;margin-right:8px">
          ${i + 1}.
        </span>${it.label}
      </div>`).join('');
    overlay.innerHTML = `
      <div style="background:#1e293b;border:1px solid rgba(255,255,255,.12);
                  border-radius:16px;padding:24px;width:min(440px,90vw);
                  max-height:80vh;overflow-y:auto;
                  box-shadow:0 20px 60px rgba(0,0,0,.5)">
        <div style="font-size:15px;font-weight:700;color:#f1f5f9;
                    margin-bottom:14px">${titulo}</div>
        ${filas}
        <button id="caja-modal-cancel"
                style="width:100%;margin-top:10px;padding:10px;border-radius:10px;
                       border:1px solid rgba(255,255,255,.15);
                       background:transparent;color:#94a3b8;cursor:pointer;
                       font-family:inherit">
          Cancelar
        </button>
      </div>`;
    document.body.appendChild(overlay);
    const close = (val) => { overlay.remove(); cb(val); };
    overlay.querySelectorAll('.caja-modal-item').forEach(el => {
      el.onmouseenter = () => el.style.background = 'rgba(16,185,129,.12)';
      el.onmouseleave = () => el.style.background = 'transparent';
      el.onclick = () => close(el.dataset.val);
    });
    overlay.querySelector('#caja-modal-cancel').onclick = () => close(null);
  },
};

// Placeholders por método de pago
const REF_PLACEHOLDERS = {
    yape: 'Nro. operación Yape (obligatorio)',
    plin: 'Nro. operación Plin (obligatorio)',
    transferencia: 'Nro. operación / CCI (obligatorio)',
    tarjeta: 'Nro. voucher / últimos 4 dígitos (obligatorio)',
    deposito: 'Nro. de operación / voucher'
};

/**
 * Truncar número de comprobante: B001-00000042 → B001-42
 */
function fmtNum(num) {
    if (!num) return '';
    return num.replace(/(-)(0+)(\d+)$/, '$1$3');
}

/**
 * Formato de método de pago con ícono
 */
function fmtMetodo(m) {
    const map = {
        efectivo: '💵', yape: '📱', plin: '📱',
        tarjeta: '💳', transferencia: '🏦', deposito: '🧾'
    };
    return `${map[m] || ''} ${(m || '').toUpperCase()}`;
}

/**
 * Badge de estado para comprobantes
 */
/* Tanda 13 — en el ambiente de prueba (marca que inyecta app/utils/sandbox.py) los comprobantes
   son simulados: nunca se rotulan «ACEPTADO SUNAT». En producción la marca no existe. */
function _esSandbox() { return window.CCPL_SANDBOX === true; }
// Tanda 19: nombre de la institución desde la configuración (caja.html → window.CCPL_INST). En producción:
// nombre «Colegio de Contadores Públicos de Loreto», corto «CCPL», región «Loreto» — lo mismo que antes estaba fijo.
function _inst() { const i = window.CCPL_INST || {}; return { nombre: i.nombre || '', corto: i.nombre_corto || i.nombre || '', region: i.region || '' }; }
function _escInst(s) { return String(s || '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])); }
const ROTULO_SIMULADO = 'SIMULADO — SIN VALOR TRIBUTARIO';

// Tanda 19: si el servidor rotula el comprobante como SIMULADO (lo emitió el simulador: sandbox, demo o local),
// se muestra así aunque la página no tenga la marca de sandbox. En producción ese rótulo no existe.
function _esRotuloSimulado(etiqueta) { return String(etiqueta || '').toUpperCase().startsWith('SIMULADO'); }

function statusBadge(s, etiqueta) {
    if (s === 'accepted' && _esRotuloSimulado(etiqueta)) return `<span class="st-badge st-warn">${ROTULO_SIMULADO}</span>`;
    const map = {
        accepted: [_esSandbox() ? ROTULO_SIMULADO : 'ACEPTADO SUNAT', _esSandbox() ? 'st-warn' : 'st-ok'],
        pending:  ['EN COLA',        'st-warn'],
        encolado: ['EN COLA',        'st-warn'],
        rejected: ['RECHAZADO',      'st-err'],
        anulado:  ['ANULADO',        'st-muted'],
        error:    ['ERROR',          'st-err'],
    };
    const [label, cls] = map[s] || [(s || '?').toUpperCase(), 'st-muted'];
    return `<span class="st-badge ${cls}">${label}</span>`;
}

// Sedes CCPL para geolocalización
const SEDES_CCPL = [
    { nombre: 'Oficina Principal', lat: -3.7486127, lng: -73.2529467, radio: 100 },
    { nombre: 'Centro Recreacional', lat: -3.793031, lng: -73.299236, radio: 100 },
];


/* ══════════════════════════════════════════════════
   INICIALIZACIÓN
   ══════════════════════════════════════════════════ */
document.addEventListener('DOMContentLoaded', () => {
    document.getElementById('geoBlock').classList.remove('active');
    iniciarApp();
    // verificarGeo(); // Desactivado temporalmente

    document.addEventListener('keydown', e => {
        if (e.key === 'F2') {
            e.preventDefault();
            const s = document.getElementById('searchInput');
            s.focus(); s.select();
        }
        if (e.key === 'Escape') {
            cerrarModal(); cerrarModalCierre(); cerrarModalLiq();
            cerrarModalAnular(); cerrarSuccess();
            document.getElementById('searchResults').classList.remove('active');
        }
        if (e.key === 'F9' && carrito.length) {
            e.preventDefault(); confirmarCobro();
        }
    });

    // Limpiar error del ref input al escribir
    document.getElementById('refInput').addEventListener('input', () => {
        document.getElementById('refInput').classList.remove('error');
        document.getElementById('refHint').classList.remove('visible');
    });
});

function iniciarApp() {
    actualizarReloj();
    setInterval(actualizarReloj, 30000);
    verificarSesion();
    cargarCats();
    cargarConceptos();
    document.getElementById('searchInput').focus();

    // Precarga desde query string (cross-link desde /secretaria)
    const _qs = new URLSearchParams(window.location.search);
    const _pre = _qs.get('dni') || _qs.get('matricula');
    // Tanda 19 (opción A): «Pagar esta cuota» desde /secretaria llega con &deuda=<id>: se carga esa cuota.
    const _deu = parseInt(_qs.get('deuda') || '', 10);
    _deudaPrecargada = (_pre && _deu > 0) ? _deu : null;
    // Tanda 19e: con la cuota pedida se va directo al carrito, sin el modal de situación
    // (sigue disponible a mano con «Ver situación completa»).
    _saltarModalPrecarga = !!_deudaPrecargada;
    if (_pre) {
        _precargarColegiado(_pre);
    }
}

async function _precargarColegiado(termino) {
    try {
        const r = await fetch(`${API}/buscar-colegiado?q=${encodeURIComponent(termino)}`);
        const arr = await r.json();
        if (Array.isArray(arr) && arr.length >= 1) {
            // Match exacto por dni o matrícula si hay varios; si no, primero
            const exact = arr.find(c =>
                (c.dni && c.dni === termino) ||
                (c.codigo_matricula && c.codigo_matricula === termino)
            );
            selCol(exact || arr[0]);
        }
    } catch (e) { /* silencioso */ }
    _saltarModalPrecarga = false;   // tanda 19e: si no se encontró, la próxima búsqueda manual abre el modal
}


/* ══════════════════════════════════════════════════
   GEOLOCALIZACIÓN (desactivada por ahora)
   ══════════════════════════════════════════════════ */
function distanciaMetros(lat1, lon1, lat2, lon2) {
    const R = 6371000;
    const dLat = (lat2 - lat1) * Math.PI / 180;
    const dLon = (lon2 - lon1) * Math.PI / 180;
    const a = Math.sin(dLat / 2) ** 2 + Math.cos(lat1 * Math.PI / 180) * Math.cos(lat2 * Math.PI / 180) * Math.sin(dLon / 2) ** 2;
    return R * 2 * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));
}

/*
function verificarGeo() { ... } // Comentado — activar cuando se requiera
*/


/* ══════════════════════════════════════════════════
   RELOJ + RESUMEN
   ══════════════════════════════════════════════════ */
function actualizarReloj() {
    document.getElementById('horaActual').textContent = new Date().toLocaleTimeString('es-PE', { hour: '2-digit', minute: '2-digit' });
}

async function cargarResumen() {
    try {
        const r = await fetch(`${API}/resumen-dia`);
        const d = await r.json();
        document.getElementById('totalDia').textContent = `S/ ${d.total_cobrado.toFixed(2)}`;
        document.getElementById('opsDia').textContent = d.cantidad_operaciones;
    } catch (e) { /* silencioso */ }
}


/* ══════════════════════════════════════════════════
   TANDA 23 — MODO «SOLO CONSULTAR» (CAJA CERRADA)
   Para cajero, secretaria, tesorero, admin, sote y decano: oculta la ventana
   «Abrir Caja» sin abrir caja. Mientras dure, NINGUNA operación sale del
   navegador: todo pedido a /api/ que no sea GET se corta aquí (un solo punto,
   cubre cobrar, anular, egresos, altas, bingazo y lo que se agregue). El
   servidor sigue mandando: las consultas exigen sesión y rol (tanda 22).
   Excepción (decisión de Duilio): las ANULACIONES no exigen caja abierta,
   así que anular-cobro y solicitar-anulacion pasan (el servidor exige su rol).
   Al mostrar de nuevo «Abrir Caja» el modo termina (para poder abrirla).
   Incluye el reenvío de comprobantes desde el historial (enlace público).
   ══════════════════════════════════════════════════ */
const _T23_ROLES_CONSULTA = ['cajero', 'secretaria', 'tesorero', 'admin', 'sote', 'decano'];
let _t23Consulta = false;
const _t23FetchReal = window.fetch.bind(window);
const _T23_MSG = 'Modo consulta: abre la caja para registrar operaciones';
const _T23_PERMITIDAS = ['/api/caja/anular-cobro', '/api/caja/solicitar-anulacion',    // anulaciones: sin caja abierta
                         '/api/caja/cobrar/preview'];                                  // vista previa: solo calcula, no guarda

window.fetch = function (input, init) {
    if (_t23Consulta) {
        const metodo = String((init && init.method) || (input && typeof input === 'object' && input.method) || 'GET').toUpperCase();
        let ruta = typeof input === 'string' ? input : ((input && input.url) || String(input || ''));
        if (ruta.startsWith(location.origin)) ruta = ruta.slice(location.origin.length);
        const permitida = _T23_PERMITIDAS.includes(ruta.split('?')[0])
            || ruta.startsWith('/api/secretaria/acuerdo-007/');   // tanda 27: condonar no es cobrar
        if (metodo !== 'GET' && metodo !== 'HEAD' && ruta.startsWith('/api/') && !permitida) {
            toast(_T23_MSG, 'err');
            return Promise.resolve(new Response(JSON.stringify({ detail: _T23_MSG }),
                { status: 409, headers: { 'Content-Type': 'application/json' } }));
        }
    }
    return _t23FetchReal(input, init);
};

function _t23PuedeConsultar() {
    return _T23_ROLES_CONSULTA.includes(String(window.CAJA_ROL || ''));
}

function _t23MostrarBotonConsulta() {          // se llama al mostrar «Abrir Caja»
    _t23SalirConsulta();
    const b = document.getElementById('btnSoloConsultar');
    if (b) b.style.display = _t23PuedeConsultar() ? '' : 'none';
}

function entrarModoConsultaCaja() {
    if (!_t23PuedeConsultar()) return;
    _t23Consulta = true;
    document.getElementById('aperturaOverlay').classList.remove('active');
    let bar = document.getElementById('t23Banner');
    if (!bar) {
        bar = document.createElement('div');
        bar.id = 't23Banner';
        bar.setAttribute('role', 'status');
        bar.style.cssText = 'position:sticky;top:0;z-index:2000;padding:8px 14px;font-size:13px;text-align:center;' +
            'background:rgba(249,198,74,.15);border-bottom:1px solid rgba(249,198,74,.5);color:#f9c64a';
        bar.innerHTML = '🔎 Modo consulta — caja cerrada. Puedes ver historial, comprobantes, sesiones y reportes. ' +
            '<button type="button" onclick="mostrarApertura()" style="margin-left:8px;background:none;border:1px solid currentColor;' +
            'color:inherit;border-radius:6px;padding:2px 10px;cursor:pointer">Abrir caja para cobrar</button>';
        document.body.insertBefore(bar, document.body.firstChild);
    }
    bar.style.display = '';
    const t = document.getElementById('headerTitle');
    if (t) t.textContent = 'Caja — solo consulta';
}

function _t23SalirConsulta() {
    _t23Consulta = false;
    const bar = document.getElementById('t23Banner');
    if (bar) bar.style.display = 'none';
}

/* Reenviar un comprobante desde el historial (caja abierta, cerrada o en modo consulta: solo usa GET).
   Usa el mismo enlace público de la tanda 21; en sandbox/demo/local el texto va marcado SIMULADO. */
async function reenviarComprobanteHistorial(paymentId, numero, monto) {
    let url = null, simulado = _esSandbox();
    try {
        const r = await fetch(`${API}/comprobante/${paymentId}/enlace-publico`);
        if (r.ok) {
            const d = await r.json();
            if (d.ruta) url = location.origin + d.ruta;
            simulado = simulado || !!d.simulado;
            if (d.numero) numero = d.numero;
        }
    } catch (e) { /* sin enlace: se comparte solo el texto */ }
    numero = numero || 'Comprobante';
    let texto = `${numero} — ${_inst().corto}\nTotal: S/ ${Number(monto || 0).toFixed(2)}`;
    if (simulado) texto += `\n${ROTULO_SIMULADO}`;
    const conEnlace = url ? `${texto}\nVer comprobante: ${url}` : texto;
    const asunto = (simulado ? '[SIMULADO] ' : '') + numero + ' — ' + _inst().corto;
    const items = [{ label: '📱 WhatsApp', value: 'wa' }, { label: '📧 Email', value: 'mail' },
                   { label: url ? '🔗 Copiar enlace' : '🔗 Copiar texto (sin enlace público)', value: 'copiar' }];
    if (navigator.share) items.push({ label: '📤 Compartir…', value: 'share' });
    cajaModal.lista(`Reenviar ${numero}${simulado ? ' · SIMULADO' : ''}`, items, async (v) => {
        if (v === 'wa') {
            window.open('https://wa.me/?text=' + encodeURIComponent(conEnlace), '_blank', 'noopener');
        } else if (v === 'mail') {
            location.href = 'mailto:?subject=' + encodeURIComponent(asunto) + '&body=' + encodeURIComponent(conEnlace);
        } else if (v === 'copiar') {
            const valor = url ? (simulado ? `${url}\n${ROTULO_SIMULADO}` : url) : texto;
            try { await navigator.clipboard.writeText(valor); }
            catch (e) {
                const ta = document.createElement('textarea');
                ta.value = valor; document.body.appendChild(ta); ta.select();
                try { document.execCommand('copy'); } catch (e2) { /* sin portapapeles */ }
                document.body.removeChild(ta);
            }
            toast(url ? 'Enlace del comprobante copiado' : 'Sin enlace público: se copió el texto', 'ok');
        } else if (v === 'share') {
            const datos = { title: asunto, text: texto };
            if (url) datos.url = url;
            try { await navigator.share(datos); } catch (e) { /* el usuario canceló */ }
        }
    });
}


/* ══════════════════════════════════════════════════
   SESIÓN DE CAJA (apertura / cierre)
   ══════════════════════════════════════════════════ */
async function verificarSesion() {
    try {
        const r = await fetch(`${API}/sesion-actual?centro_costo_id=1`);
        const d = await r.json();
        if (d.caja_abierta && d.sesion) {
            sesion = d.sesion;
            abrirCajaUI();
            toast(`📋 Sesión activa desde ${sesion.hora_apertura}. Puedes continuar cobrando.`, 'ok');
        } else {
            mostrarApertura();
        }
    } catch (e) { /* silencioso */ }
    cargarResumen();
}

function mostrarApertura() {
    _t23MostrarBotonConsulta();   // tanda 23
    document.getElementById('aperturaOverlay').classList.add('active');
    document.getElementById('aperturaCentro').innerHTML =
        '<option value="1">Oficina Principal</option>' +
        '<option value="2">Restaurante</option>' +
        '<option value="3">Cafetín</option>' +
        '<option value="4">Hotel</option>' +
        '<option value="5">Bazar / Merchandising</option>' +
        '<option value="6">Centro Recreacional</option>';
    setTimeout(() => {
        document.getElementById('aperturaMontoInput').focus();
        document.getElementById('aperturaMontoInput').select();
    }, 300);
}

/* Tanda 12 — el aviso (toast) queda DETRÁS de la ventana de apertura (capa 5000 opaca vs 3000):
   el rechazo del servidor se muestra dentro de la ventana, debajo del botón. */
function _aperturaMsg(texto) {
    const ov = document.getElementById('aperturaOverlay');
    let el = document.getElementById('aperturaMsg');
    if (!el && ov) {
        el = document.createElement('div');
        el.id = 'aperturaMsg';
        el.setAttribute('role', 'alert');
        el.style.cssText = 'margin-top:12px;padding:10px 12px;border-radius:8px;font-size:13px;line-height:1.4;' +
            'background:rgba(239,68,68,.12);border:1px solid rgba(239,68,68,.45);color:#fecaca;text-align:left;display:none';
        const btn = ov.querySelector('.btn-abrir');
        (btn ? btn.parentNode : (ov.querySelector('.apertura-box') || ov)).appendChild(el);
    }
    if (!el) return;
    el.textContent = texto || '';
    el.style.display = texto ? 'block' : 'none';
}
function _textoDetalle(d, porDefecto) {
    const det = d && d.detail;
    if (typeof det === 'string') return det;
    if (det && typeof det === 'object' && !Array.isArray(det)) return det.error || det.mensaje || det.msg || porDefecto;
    if (Array.isArray(det) && det.length) return det.map(x => (x && x.msg) || String(x)).join(' · ');
    return (d && (d.mensaje || d.error)) || porDefecto;
}

async function ejecutarApertura() {
    const m = parseFloat(document.getElementById('aperturaMontoInput').value) || 0;
    const c = parseInt(document.getElementById('aperturaCentro').value) || 1;
    const btn = document.querySelector('#aperturaOverlay .btn-abrir');
    const txtBtn = btn ? btn.textContent : '';
    _aperturaMsg('');
    if (btn) { btn.disabled = true; btn.textContent = 'Abriendo…'; }
    try {
        const r = await fetch(`${API}/abrir-caja`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ monto_apertura: m, centro_costo_id: c })
        });
        const d = await r.json().catch(() => ({}));
        if (r.ok && d.success) {
            document.getElementById('aperturaOverlay').classList.remove('active');
            toast(d.mensaje, 'ok');
            verificarSesion();
        } else {
            _aperturaMsg(_textoDetalle(d, 'No se pudo abrir la caja (error ' + r.status + ').'));
        }
    } catch (e) {
        _aperturaMsg('No se pudo conectar con el servidor. Revisa la conexión e intenta de nuevo.');
    } finally {
        if (btn) { btn.disabled = false; btn.textContent = txtBtn || 'Abrir Caja'; }
    }
}

function abrirCajaUI() {
    _t23SalirConsulta();   // tanda 23
    document.getElementById('aperturaOverlay').classList.remove('active');
    document.getElementById('sesionIndicator').style.display = 'flex';
    document.getElementById('sesionInfo').textContent = `${sesion.centro_costo} · ${sesion.hora_apertura}`;
    document.getElementById('headerTitle').textContent = `Caja — ${sesion.centro_costo}`;
    document.getElementById('btnCerrar').style.display = 'block';
    document.getElementById('btnEgreso').style.display = 'block';
    const be = document.getElementById('btnExportComprob');
    if (be) be.style.display = 'block';
}

/* Export de comprobantes del día (una fila por concepto) → Excel */
function exportarComprobantesDia() {
    const cc = (sesion && sesion.centro_costo_id) ? sesion.centro_costo_id : 1;
    window.open(`${API}/export-comprobantes-dia?centro_costo_id=${cc}`, '_blank');
}


/* ══════════════════════════════════════════════════
   CIERRE DE CAJA
   ══════════════════════════════════════════════════ */
function mostrarCierreCaja() {
    if (!sesion) return;
    fetch(`${API}/sesion-actual?centro_costo_id=${sesion.centro_costo_id || 1}`)
        .then(r => r.json())
        .then(d => {
            if (!d.sesion) return;
            sesion = d.sesion;
            totalEsperado = sesion.total_esperado;
            document.getElementById('cierreResumen').innerHTML = `
                <div class="c-row"><span>Apertura</span><span class="cmonto">S/ ${sesion.monto_apertura.toFixed(2)}</span></div>
                <div class="c-row"><span>Cobros efectivo</span><span class="cmonto" style="color:var(--green)">+ S/ ${sesion.total_cobros_efectivo.toFixed(2)}</span></div>
                <div class="c-row"><span>(-) Anulaciones del día (NC)</span><span class="cmonto" style="color:var(--red)">- S/ ${(sesion.total_anulaciones_efectivo||0).toFixed(2)}</span></div>
                <div class="c-row"><span>Cobros digitales</span><span class="cmonto" style="color:var(--accent)">S/ ${sesion.total_cobros_digital.toFixed(2)}</span></div>
                <div class="c-row"><span>Egresos (neto)</span><span class="cmonto" style="color:var(--red)">- S/ ${sesion.total_egresos.toFixed(2)}</span></div>
                <div class="c-row"><span>Operaciones</span><span class="cmonto">${sesion.cantidad_operaciones}</span></div>
                <div class="c-row total"><span>Esperado en caja</span><span class="cmonto" style="color:var(--green)">S/ ${sesion.total_esperado.toFixed(2)}</span></div>`;
            document.getElementById('cierreMontoInput').value = '';
            document.getElementById('cierreDiff').style.display = 'none';
            document.getElementById('cierreObsCont').style.display = 'none';
            document.getElementById('modalCierre').classList.add('active');
            document.getElementById('cierreMontoInput').focus();
        });
}

function calcDiff() {
    const v = parseFloat(document.getElementById('cierreMontoInput').value);
    const el = document.getElementById('cierreDiff');
    if (isNaN(v)) { el.style.display = 'none'; document.getElementById('cierreObsCont').style.display = 'none'; return; }
    const d = v - totalEsperado;
    el.style.display = 'block';
    if (Math.abs(d) < 0.01) {
        el.className = 'c-diff ok'; el.textContent = '✓ Caja cuadrada';
        document.getElementById('cierreObsCont').style.display = 'none';
    } else if (d > 0) {
        el.className = 'c-diff over'; el.textContent = `Sobrante: + S/ ${d.toFixed(2)}`;
        document.getElementById('cierreObsCont').style.display = Math.abs(d) > 50 ? 'block' : 'none';
    } else {
        el.className = 'c-diff under'; el.textContent = `Faltante: - S/ ${Math.abs(d).toFixed(2)}`;
        document.getElementById('cierreObsCont').style.display = Math.abs(d) > 50 ? 'block' : 'none';
    }
}

function cerrarModalCierre() {
    document.getElementById('modalCierre').classList.remove('active');
}

async function ejecutarCierre() {
    const m = parseFloat(document.getElementById('cierreMontoInput').value);
    if (isNaN(m)) { toast('Ingresa monto', 'err'); return; }
    const obs = document.getElementById('cierreObsInput').value.trim();
    if (Math.abs(m - totalEsperado) > 50 && !obs) { toast('Dif >S/50: observación obligatoria', 'err'); return; }
    try {
        const r = await fetch(`${API}/cerrar-caja/${sesion.id}`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ monto_cierre: m, observaciones: obs || null })
        });
        const d = await r.json();
        if (d.success) {
            cerrarModalCierre();
            // Mostrar modal de cierre exitoso si hay resumen
            if (d.resumen) {
                mostrarCierreExitoso(sesion.id, d.resumen, d.mensaje);
            } else {
                toast(d.mensaje, 'ok');
            }
            sesion = null;
            document.getElementById('sesionIndicator').style.display = 'none';
            document.getElementById('btnCerrar').style.display = 'none';
            document.getElementById('btnEgreso').style.display = 'none';
            if (!d.resumen) setTimeout(() => mostrarApertura(), 1500);
        } else {
            toast(d.detail || 'Error', 'err');
        }
    } catch (e) { toast('Error', 'err'); }
}

function mostrarCierreExitoso(sesionId, resumen, mensaje) {
    ultimaSesionCerrada = sesionId;
    const dif = resumen.diferencia || 0;
    const difColor = Math.abs(dif) < 0.01 ? 'var(--green)' : (dif < 0 ? 'var(--red)' : 'var(--yellow)');
    const difIcon = Math.abs(dif) < 0.01 ? '✓ Cuadra' : (dif < 0 ? '⚠ Faltante' : '⚠ Sobrante');

    document.getElementById('cierreResumenBox').innerHTML = `
        <div style="display:flex;justify-content:space-between;"><span style="color:var(--text-sec);">Apertura</span><span>S/ ${(resumen.monto_apertura || 0).toFixed(2)}</span></div>
        <div style="display:flex;justify-content:space-between;"><span style="color:var(--text-sec);">(+) Efectivo</span><span>S/ ${(resumen.total_cobros_efectivo || 0).toFixed(2)}</span></div>
        <div style="display:flex;justify-content:space-between;"><span style="color:var(--text-sec);">(-) Anulaciones (NC)</span><span>S/ ${(resumen.total_anulaciones_efectivo || 0).toFixed(2)}</span></div>
        <div style="display:flex;justify-content:space-between;"><span style="color:var(--text-sec);">(+) Digital</span><span>S/ ${(resumen.total_cobros_digital || 0).toFixed(2)}</span></div>
        <div style="display:flex;justify-content:space-between;"><span style="color:var(--text-sec);">(-) Egresos</span><span>S/ ${(resumen.total_egresos || 0).toFixed(2)}</span></div>
        <hr style="border:none;border-top:1px solid var(--border);margin:8px 0;">
        <div style="display:flex;justify-content:space-between;"><span style="font-weight:600;">Esperado</span><span style="font-weight:600;">S/ ${(resumen.total_esperado || 0).toFixed(2)}</span></div>
        <div style="display:flex;justify-content:space-between;"><span style="color:var(--text-sec);">Declarado</span><span>S/ ${(resumen.monto_cierre || 0).toFixed(2)}</span></div>
        <hr style="border:none;border-top:1px solid var(--border);margin:8px 0;">
        <div style="display:flex;justify-content:space-between;font-size:15px;font-weight:700;">
            <span>Diferencia</span>
            <span style="color:${difColor};">${dif >= 0 ? '+' : ''}${dif.toFixed(2)} ${difIcon}</span>
        </div>
        <div style="text-align:center;margin-top:8px;font-size:11px;color:var(--text-sec);">${resumen.cantidad_operaciones || 0} operaciones</div>`;

    document.getElementById('modalCierreExitoso').style.display = 'flex';
}

function descargarPDFCierre() {
    if (ultimaSesionCerrada) {
        const url = `/api/caja/cierre-caja/${ultimaSesionCerrada}/pdf`;
        const win = window.open(url, '_blank');
        if (!win || win.closed) {
            const a = document.createElement('a');
            a.href = url; a.target = '_blank'; a.click();
        }
    }
}

function cerrarModalCierreExitoso() {
    document.getElementById('modalCierreExitoso').style.display = 'none';
    window.location.href = '/caja';
}


/* ══════════════════════════════════════════════════
   BÚSQUEDA DE COLEGIADOS
   ══════════════════════════════════════════════════ */
let sT;
document.addEventListener('DOMContentLoaded', () => {
    const searchInput = document.getElementById('searchInput');
    if (searchInput) {
        searchInput.addEventListener('input', e => {
            clearTimeout(sT);
            const q = e.target.value.trim();
            if (q.length < 2) { document.getElementById('searchResults').classList.remove('active'); return; }
            sT = setTimeout(() => buscar(q), 300);
        });
        searchInput.addEventListener('focus', e => {
            if (e.target.value.trim().length >= 2) document.getElementById('searchResults').classList.add('active');
        });
    }
    document.addEventListener('click', e => {
        if (!e.target.closest('.search-card')) document.getElementById('searchResults').classList.remove('active');
    });
});

async function buscar(q) {
    try {
        const r = await fetch(`${API}/buscar-colegiado?q=${encodeURIComponent(q)}`);
        renderRes(await r.json());
    } catch (e) { toast('Error', 'err'); }
}

// Resultados de la última búsqueda: la fila pasa SOLO el id (numérico, no rompe la cadena);
// selColById resuelve el objeto completo por id. Evita meter el nombre en el onclick inline
// (un apóstrofo/comilla en el nombre rompía el JS → el clic no cargaba la deuda).
let _resCol = [];
function _esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
}

function renderRes(arr) {
    _resCol = arr || [];
    const c = document.getElementById('searchResults');
    if (!arr.length) {
        c.innerHTML = '<div style="padding:12px;color:var(--text-muted);text-align:center;font-size:11px;">Sin resultados</div>';
        c.classList.add('active'); return;
    }
    c.innerHTML = arr.map(r => `<div class="search-result-item" onclick="selColById(${r.id})">
        <div class="result-info"><div class="result-name">${_esc(r.apellidos_nombres)}</div>
        <div class="result-meta">DNI ${_esc(r.dni)} · Mat. ${_esc(r.codigo_matricula || '-')}
        ${r.condicion === 'vitalicio'
            ? '<span class="badge" style="background:#f59e0b;color:#000;font-weight:700">VITALICIO</span>'
            : `<span class="badge badge-${r.habilitado ? 'ok' : 'no'}">${r.habilitado ? 'HÁBIL' : 'INHÁBIL'}</span>`
        }
        ${r.es_transeunte ? '<span class="badge" style="background:#8b5cf6;color:#fff;font-weight:700;margin-left:4px">TRANSEÚNTE</span>' : ''}
        </div></div>
        <div class="result-deuda ${r.total_deuda > 0 ? 'tiene' : 'no-tiene'}">${r.total_deuda > 0 ? `S/ ${r.total_deuda.toFixed(2)}` : 'Al día ✓'}</div>
    </div>`).join('');
    c.classList.add('active');
}

function selColById(id) {
    const col = _resCol.find(x => x.id === id);
    if (col) selCol(col);
}

/* Tanda 13 — la cabecera del colegiado se actualiza sola tras un cobro o al crear un plan:
   vuelve a pedir sus datos (misma búsqueda que la pantalla) y repinta condición y deuda,
   sin reabrir el modal ni cambiar de pestaña. */
async function refrescarCabeceraCol() {
    if (!colActual) return;
    const id = colActual.id;
    const q = (colActual.dni && String(colActual.dni).length >= 7) ? String(colActual.dni) : (colActual.codigo_matricula || '');
    if (!q) return;
    try {
        const r = await fetch(`${API}/buscar-colegiado?q=${encodeURIComponent(q)}`);
        if (!r.ok) return;
        const arr = await r.json();
        const nuevo = (arr || []).find(x => x.id === id);
        if (nuevo && colActual && colActual.id === id) {
            colActual = nuevo;
            _pintarCabeceraCol(nuevo);
        }
    } catch (e) { /* silencioso: la cabecera queda como estaba */ }
}

/* ══ TANDA 35: franja de deuda siempre visible + la ficha se actualiza sola tras cada acción ══ */
function _t35Sol(v) { return 'S/ ' + Number(v || 0).toLocaleString('es-PE', { minimumFractionDigits: 2, maximumFractionDigits: 2 }); }
async function t35FranjaCaja(colId) {
    const card = document.getElementById('colCard');
    if (!card || !colId) return;
    let fr = document.getElementById('t35FranjaCaja');
    if (!fr) {
        fr = document.createElement('div');
        fr.id = 't35FranjaCaja';
        fr.style.cssText = 'position:sticky;top:0;z-index:30;margin:8px 0;padding:8px 11px;border-radius:10px;' +
            'background:rgba(15,23,42,.96);border:1px solid rgba(56,189,248,.35);box-shadow:0 4px 14px rgba(0,0,0,.35);' +
            'font-size:12px;line-height:1.5;color:#e2e8f0;display:none;';
        card.parentNode.insertBefore(fr, card.nextSibling);
    }
    try {
        const r = await fetch(`/api/secretaria/resumen-deuda/${colId}`, { credentials: 'same-origin' });
        if (!r.ok) { fr.style.display = 'none'; return; }
        const d = await r.json();
        if (!colActual || colActual.id !== colId) return;
        const plan = d.plan && d.plan.numero ? ` (${_esc(d.plan.numero)})` : '';
        fr.innerHTML =
            `<div style="display:flex;flex-wrap:wrap;gap:4px 9px;align-items:baseline;">` +
            `<span>Deuda ${_esc(d.anio)} <b>${_t35Sol(d.deuda_del_anio)}</b></span><span style="color:#64748b;">+</span>` +
            `<span>Deuda anterior <b>${_t35Sol(d.deuda_anterior)}</b></span><span style="color:#64748b;">+</span>` +
            `<span>Saldo de fraccionamiento${plan} <b>${_t35Sol(d.saldo_fraccionamiento)}</b></span><span style="color:#64748b;">=</span>` +
            `<span style="font-size:13.5px;">TOTAL DE DEUDA <b style="color:#fca5a5;">${_t35Sol(d.total)}</b></span></div>` +
            (Number(d.por_vencer) > 0
                ? `<div style="color:#fcd34d;font-size:11px;margin-top:2px;">Por vencer ${_t35Sol(d.por_vencer)} — cuotas del mes en curso y siguientes; no suman al total (se pueden cobrar o fraccionar).</div>`
                : '');
        fr.style.display = '';
    } catch (e) { fr.style.display = 'none'; }
}

(function _t35AutoRefrescoCaja() {
    if (window._t35FetchEnvueltoCaja) return;
    window._t35FetchEnvueltoCaja = true;
    const _orig = window.fetch.bind(window);
    let _t = null;
    window.fetch = async function (url, opts) {
        const resp = await _orig(url, opts);
        try {
            const m = ((opts && opts.method) || 'GET').toUpperCase();
            const u = String(url || '');
            if (m !== 'GET' && resp.ok && u.indexOf('/api/') === 0 && u.indexOf('/buscar') < 0 && u.indexOf('/preview') < 0 && colActual) {
                const id = colActual.id;
                clearTimeout(_t);
                _t = setTimeout(() => {
                    if (!colActual || colActual.id !== id) return;
                    try { refrescarCabeceraCol(); } catch (e) { /* nada */ }
                    try { cargarDeudas(id); } catch (e) { /* nada */ }
                }, 600);
            }
        } catch (e) { /* el refresco nunca rompe la acción */ }
        return resp;
    };
})();

/* ══ TANDA 34: propuesta de fraccionamiento pendiente de la cuota inicial (aviso + «Activar plan») ══ */
async function t34AvisoCaja(colId) {
    const card = document.getElementById('colCard');
    if (!card || !colId) return;
    let box = document.getElementById('t34CajaAviso');
    if (!box) {
        box = document.createElement('div');
        box.id = 't34CajaAviso';
        box.style.cssText = 'display:none;margin-top:8px;padding:8px 10px;border-radius:8px;font-size:12px;line-height:1.45;' +
            'background:rgba(245,158,11,.10);border:1px solid rgba(245,158,11,.4);color:#fcd34d;';
        card.appendChild(box);
    }
    try {
        const r = await fetch(`/api/secretaria/propuestas/colegiado/${colId}`, { credentials: 'same-origin' });
        const d = r.ok ? await r.json() : {};
        if (!colActual || colActual.id !== colId) return;
        const p = d.propuesta;
        if (!p) { box.style.display = 'none'; box.innerHTML = ''; return; }
        box.innerHTML = _esc(p.aviso || '') +
            (p.ultimo_fallo ? `<div style="color:#fca5a5;margin-top:3px;">Último intento de activación: ${_esc(p.ultimo_fallo.motivo)}</div>` : '') +
            ` <button type="button" onclick="t34ActivarCaja(${p.id})" style="margin-left:4px;padding:2px 9px;border-radius:6px;font-size:11.5px;font-weight:600;cursor:pointer;background:#15803d;border:1px solid #15803d;color:#ecfdf5;">Activar plan</button>`;
        box.style.display = '';
    } catch (e) { /* sin aviso: no bloquea la ficha */ }
}

async function t34ActivarCaja(fraccId) {
    try {
        const r = await fetch(`/api/secretaria/propuestas/${fraccId}/activar`, { method: 'POST', credentials: 'same-origin' });
        const d = await r.json().catch(() => ({}));
        if (!r.ok) { toast(d.detail || 'No se pudo activar el plan', 'err'); return; }
        toast(d.mensaje || 'Plan activado', 'ok');
        if (typeof refrescarCabeceraCol === 'function') refrescarCabeceraCol();
        if (typeof cargarDeudas === 'function' && colActual) cargarDeudas(colActual.id);
    } catch (e) { toast('Error de conexión', 'err'); }
}

function _pintarCabeceraCol(col) {
    document.getElementById('colCard').classList.add('active');
    try { t34AvisoCaja(col.id); } catch (e) { /* tanda 34: aviso de propuesta */ }
    try { t35FranjaCaja(col.id); } catch (e) { /* tanda 35: franja de deuda */ }
    document.getElementById('colAvatar').textContent = col.apellidos_nombres.split(' ').slice(0, 2).map(n => n[0]).join('');
    document.getElementById('colName').textContent = col.apellidos_nombres;
    document.getElementById('colDetail').textContent = `DNI ${col.dni} · Mat. ${col.codigo_matricula || '-'} · Deuda: S/ ${col.total_deuda.toFixed(2)}`;
    const b = document.getElementById('colBadge');
    // zClaude-97b: tripartito VITALICIO / HÁBIL / INHÁBIL
    if (col.condicion === 'vitalicio') {
        b.textContent = 'VITALICIO';
        b.className = 'badge';
        b.style.background = '#f59e0b';
        b.style.color = '#000';
        b.style.fontWeight = '700';
    } else {
        b.textContent = col.habilitado ? 'HÁBIL' : 'INHÁBIL';
        b.className = `badge badge-${col.habilitado ? 'ok' : 'no'}`;
        b.style.background = '';
        b.style.color = '';
        b.style.fontWeight = '';
    }
    // zClaude-97f: badge adicional TRANSEÚNTE (violeta, al lado)
    let bTrans = b.parentNode?.querySelector('.badge-transeunte');
    if (col.es_transeunte) {
        if (!bTrans) {
            bTrans = document.createElement('span');
            bTrans.className = 'badge badge-transeunte';
            bTrans.style.background = '#8b5cf6';
            bTrans.style.color = '#fff';
            bTrans.style.fontWeight = '700';
            bTrans.style.marginLeft = '6px';
            b.parentNode?.insertBefore(bTrans, b.nextSibling);
        }
        bTrans.textContent = 'TRANSEÚNTE';
    } else if (bTrans) {
        bTrans.remove();
    }
}

function selCol(col) {
    // Tanda 13: al cambiar de colegiado, el carrito NO conserva deudas del anterior (se cobrarían a otro).
    if (colActual && colActual.id !== col.id) {
        const antes = carrito.length;
        carrito = carrito.filter(i => i.tipo !== 'deuda' && i.tipo !== 'cuota_mes');   // tanda 52: meses por crear también
        pmReset();
        if (carrito.length !== antes) {
            renderCarrito();
            toast('Se quitaron del carrito las deudas del colegiado anterior', 'warn');
        }
        deudasDisp = [];
        try { _deudaSel.clear(); } catch (e) {}
    }
    colActual = col;
    document.getElementById('searchResults').classList.remove('active');
    document.getElementById('searchInput').value = '';
    _pintarCabeceraCol(col);
    cargarDeudas(col.id);
    cambiarTab('deudas');

    // Cross-link a /secretaria
    const ls = document.getElementById('linkSecretaria');
    if (ls) {
        const ref = col.dni || col.codigo_matricula || '';
        ls.href = `/secretaria?dni=${encodeURIComponent(ref)}`;
        ls.style.display = ref ? 'inline-block' : 'none';
    }

    // zClaude-95c: el modal (Deuda/Fracc./Bingazo/Beneficios) se abre para TODOS
    // los colegiados, no solo inhábiles, para permitir gestionar Bingazo a hábiles.
    if (_saltarModalPrecarga) { _saltarModalPrecarga = false; return; }
    setTimeout(() => abrirModalInhabil(col), 200);
}

function limpiarCol() {
    cerrarModalInhabil();
    colActual = null; deudasDisp = [];
    document.getElementById('colCard').classList.remove('active');
    document.getElementById('panelDeudas').innerHTML = '<div class="empty"><div class="empty-icon">📋</div><div class="empty-title">Busca un colegiado</div><div class="empty-desc">DNI, matrícula o nombre</div></div>';
    document.getElementById('cntDeudas').textContent = '0';
    carrito = carrito.filter(i => i.tipo !== 'deuda' && i.tipo !== 'cuota_mes');   // tanda 52
    pmReset();
    renderCarrito();
    document.getElementById('searchInput').focus();

    const ls = document.getElementById('linkSecretaria');
    if (ls) ls.style.display = 'none';

    // ← AÑADIR ESTA LÍNEA:
    limpiarSituacion();
}


/* ══════════════════════════════════════════════════
   DEUDAS
   ══════════════════════════════════════════════════ */
let _deudaPrecargada = null;   // tanda 19: cuota pedida desde /secretaria (una sola vez)
let _saltarModalPrecarga = false;   // tanda 19e: esa llegada no abre el modal de situación

async function cargarDeudas(id) {
    try {
        const r = await fetch(`${API}/deudas/${id}`);
        const d = await r.json();
        if (!colActual || colActual.id !== id) return;   // tanda 13: respuesta de otro colegiado
        deudasDisp = d.deudas || [];
        avisosExt = {};
        renderDeudas();
        if (_deudaPrecargada) {
            const pedida = _deudaPrecargada;
            _deudaPrecargada = null;
            if (deudasDisp.some(x => x.id === pedida)) {
                if (!carrito.some(x => x.tipo === 'deuda' && x.deuda_id === pedida)) togDeuda(pedida);
            } else {
                toast('Esa cuota ya no figura como pendiente', 'err');
            }
        }
    } catch (e) { toast('Error', 'err'); }
    // Fase 3: aviso de pago externo. Va APARTE del cobro: si falla, el cobro sigue.
    cargarAvisosExternos(id);
    // Tanda 45: pronto pago (aparte: si falla, el cobro sigue).
    cargarProntoPago(id);
    // Tanda 52: «Pagar meses» abierto → se refresca (tras un cobro, los meses pasan a pagados).
    if (_pmAbierto && _pmCol === id) pmCargar(id, _pmAnio);
}

// Fase 3 — cruce de pagos externos (solicitud pendiente / pago registrado).
// NUNCA lanza: su fallo no debe afectar el flujo de cobro.
let avisosExt = {};
function cargarAvisosExternos(id) {
    fetch(`/caja/avisos-externos/${id}`)
        .then(r => r.ok ? r.json() : {})
        .then(a => { if (!colActual || colActual.id !== id) return; avisosExt = a || {}; renderDeudas(); })
        .catch(() => { /* silencioso: el cobro no depende del aviso */ });
}
function avisoExtHtml(id) {
    const av = avisosExt[id];
    if (!av) return '';
    const col = av.tipo === 'registrado' ? '#ef6b6b' : '#f59e0b';
    const msg = (av.mensaje || '').replace(/"/g, '&quot;');
    return `<div class="d-aviso-ext" style="font-size:11px;margin-top:3px;color:${col}" title="${msg}">⚠ ${av.corto}</div>`;
}

function renderDeudas() {
    const p = document.getElementById('panelDeudas');
    document.getElementById('cntDeudas').textContent = deudasDisp.length;
    if (!deudasDisp.length) {
        p.innerHTML = ppBannerHtml() + pmHtml() + '<div class="empty"><div class="empty-icon">✅</div><div class="empty-title">Sin deudas pendientes</div></div>';
        return;
    }
    const sel = carrito.filter(i => i.tipo === 'deuda').map(i => i.deuda_id);
    p.innerHTML = ppBannerHtml() + pmHtml() + `<div class="section-box red"><div class="sec-title red">📋 Deudas pendientes</div>
        <button class="btn-sel-all" onclick="selTodas()">Seleccionar todas (${deudasDisp.length})</button>
        ${deudasDisp.map(d => `<div class="deuda-row ${sel.includes(d.id) ? 'selected' : ''}" onclick="togDeuda(${d.id})">
            <div class="d-check">${sel.includes(d.id) ? '✓' : ''}</div>
            <div class="d-info"><div class="d-concepto">${d.concepto}${avisosExt[d.id] ? ' ⚠' : ''}</div><div class="d-periodo">${d.periodo || ''} ${d.fecha_vencimiento ? '· Vence: ' + d.fecha_vencimiento : ''}</div>${avisoExtHtml(d.id)}</div>
            <div class="d-monto">S/ ${d.saldo.toFixed(2)}</div>
        </div>`).join('')}</div>`;
}

function togDeuda(id) {
    if (ppEsPaquete(id)) { ppTogPaquete(); return; }   // tanda 48: el paquete va entero
    const i = carrito.findIndex(x => x.tipo === 'deuda' && x.deuda_id === id);
    if (i >= 0) carrito.splice(i, 1);
    else {
        const d = deudasDisp.find(x => x.id === id);
        if (d) carrito.push({ tipo: 'deuda', deuda_id: d.id, descripcion: `${d.concepto} ${d.periodo || ''}`.trim(), monto: d.saldo, saldo: d.saldo });
    }
    renderDeudas(); renderCarrito();
}

function selTodas() {
    carrito = carrito.filter(i => i.tipo !== 'deuda');
    deudasDisp.forEach(d => carrito.push({ tipo: 'deuda', deuda_id: d.id, descripcion: `${d.concepto} ${d.periodo || ''}`.trim(), monto: d.saldo, saldo: d.saldo }));
    renderDeudas(); renderCarrito();
}


/* ══════════════════════════════════════════════════
   TANDA 45 — PRONTO PAGO (campaña con parámetros; reemplaza el aviso fijo de «Campaña Febrero/Marzo»)
   Las cuotas se preparan al precio neto en el servidor y se cobran como deudas normales.
   Su monto NO se edita en el carrito (traba SOLO de pantalla: el servidor de Caja no se toca).
   ══════════════════════════════════════════════════ */
let _pp = null;              // estado del pronto pago del colegiado en pantalla
let _ppIds = new Set();      // cuotas preparadas (monto fijo en el carrito)
let _ppCol = null;           // colegiado al que corresponde _pp

async function cargarProntoPago(id) {
    try {
        const r = await fetch(`/api/pronto-pago/estado/${id}`);
        const e = r.ok ? await r.json() : null;
        if (!colActual || colActual.id !== id) return;
        _pp = e; _ppCol = id;
        _ppIds = new Set((e && e.preparadas_ids) || []);
    } catch (err) { _pp = null; }
    renderDeudas(); renderCarrito();
}

// Tanda 48: con «exigir el año completo», las cuotas preparadas forman UN paquete (se agregan y quitan juntas).
function ppEsPaquete(id) { return !!(_pp && _pp.exigir && _ppIds.has(id)); }
function ppTogPaquete() {
    const dentro = carrito.some(x => x.tipo === 'deuda' && _ppIds.has(x.deuda_id));
    carrito = carrito.filter(x => !(x.tipo === 'deuda' && _ppIds.has(x.deuda_id)));
    if (!dentro) {
        deudasDisp.filter(z => _ppIds.has(z.id)).forEach(x =>
            carrito.push({ tipo: 'deuda', deuda_id: x.id, descripcion: `${x.concepto} ${x.periodo || ''}`.trim(), monto: x.saldo, saldo: x.saldo, pronto: true }));
    }
    renderDeudas(); renderCarrito();
}

function ppBannerHtml() {
    const e = _pp;
    if (!e || !e.disponible || !colActual || _ppCol !== colActual.id) return '';
    if (e.exigir && e.paquete) {
        // Tanda 48: un único paquete con TODAS las cuotas del año que faltan (sin elegir meses).
        const q = e.paquete;
        return `<div class="section-box" id="ppBox" style="border:1px solid rgba(245,158,11,.35);background:rgba(245,158,11,.07);margin-bottom:10px">
        <div style="font-size:12px;font-weight:700;color:#f59e0b">🎯 Pronto pago ${e.anio} — ${e.pct}% de descuento pagando todo el año</div>
        <div style="font-size:11px;color:#94a3b8;margin:3px 0 8px">${e.leyenda || ''}</div>
        <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap">
            <div id="ppPaquete" style="flex:1;min-width:180px;font-size:12px;color:#e2e8f0">Paquete: ${q.cuotas} cuota${q.cuotas === 1 ? '' : 's'} (${q.desde}${q.cuotas > 1 ? ' a ' + q.hasta : ''}) · <b>S/ ${q.total.toFixed(2)}</b> <span style="color:#64748b;text-decoration:line-through">S/ ${q.normal.toFixed(2)}</span></div>
            <button class="btn-sel-all" id="ppBtn" onclick="ppPreparar()" style="margin:0">Agregar el paquete al cobro</button>
        </div>
    </div>`;
    }
    const n = e.elegibles || 0;
    const libres = (e.meses || []).filter(m => ['por_crear', 'pendiente', 'preparada'].includes(m.estado));
    const opts = libres.map((m, i) => `<option value="${i + 1}"${i + 1 === n ? ' selected' : ''}>${i + 1} cuota${i ? 's' : ''} — hasta ${m.etiqueta} · S/ ${((i + 1) * e.neto).toFixed(2)}</option>`).join('');
    return `<div class="section-box" id="ppBox" style="border:1px solid rgba(245,158,11,.35);background:rgba(245,158,11,.07);margin-bottom:10px">
        <div style="font-size:12px;font-weight:700;color:#f59e0b">🎯 Pronto pago ${e.anio} — ${e.pct}% de descuento</div>
        <div style="font-size:11px;color:#94a3b8;margin:3px 0 8px">${e.leyenda || ''}</div>
        <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap">
            <select id="ppMeses" style="flex:1;min-width:180px;padding:5px;background:#1e293b;border:1px solid #334155;border-radius:4px;color:#e2e8f0;font-size:12px">${opts}</select>
            <button class="btn-sel-all" id="ppBtn" onclick="ppPreparar()" style="margin:0">Agregar al cobro</button>
        </div>
    </div>`;
}

async function ppPreparar() {
    if (!colActual || !_pp || !_pp.disponible || _ppCol !== colActual.id) return;
    const id = colActual.id;
    const meses = (_pp.exigir && _pp.paquete) ? _pp.paquete.cuotas   // tanda 48: siempre el paquete completo
        : parseInt((document.getElementById('ppMeses') || {}).value || '0', 10);
    const btn = document.getElementById('ppBtn');
    if (btn) btn.disabled = true;
    try {
        const r = await fetch('/api/pronto-pago/preparar', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ colegiado_id: id, meses })
        });
        const d = await r.json().catch(() => ({}));
        if (!r.ok) { toast((d && d.detail) || 'No se pudo preparar el pronto pago', 'err'); if (btn) btn.disabled = false; return; }
        const tocadas = new Set([...(d.deuda_ids || []), ...((d.liberadas || []).map(x => x.deuda_id))]);
        carrito = carrito.filter(x => !(x.tipo === 'deuda' && (tocadas.has(x.deuda_id) || _ppIds.has(x.deuda_id))));
        await cargarDeudas(id);
        if (!colActual || colActual.id !== id) return;
        _ppIds = new Set(d.deuda_ids || []);
        (d.deuda_ids || []).forEach(did => {
            const x = deudasDisp.find(z => z.id === did);
            if (x && !carrito.some(c => c.tipo === 'deuda' && c.deuda_id === did))
                carrito.push({ tipo: 'deuda', deuda_id: x.id, descripcion: `${x.concepto} ${x.periodo || ''}`.trim(), monto: x.saldo, saldo: x.saldo, pronto: true });
        });
        renderDeudas(); renderCarrito();
        toast(d.mensaje || 'Pronto pago listo', 'ok');
    } catch (err) { toast('Error de conexión', 'err'); if (btn) btn.disabled = false; }
}


/* ══════════════════════════════════════════════════
   TANDA 52 — PAGAR CUALQUIER MES Y AÑO (incluye «Adelantar cuotas»)
   El servidor dice el estado de cada mes (/api/caja/meses/{id}?anio=). Un mes que ya existe se cobra como deuda
   (admite pago a cuenta); uno que no existe va como «cuota_mes»: Caja lo crea y lo cobra en la MISMA operación
   (si el cobro falla, no queda nada). Precio del catálogo. No se ofrece a vitalicios, retirados, fallecidos ni
   suspendidos (lo decide el servidor y lo explica).
   ══════════════════════════════════════════════════ */
let _pm = null;            // respuesta del servidor para el año en pantalla
let _pmCol = null;         // colegiado al que corresponde
let _pmAnio = null;
let _pmAbierto = false;
let _pmCargando = false;
const PM_MES_CORTO = ['', 'Ene', 'Feb', 'Mar', 'Abr', 'May', 'Jun', 'Jul', 'Ago', 'Set', 'Oct', 'Nov', 'Dic'];
const PM_COLOR = {
    pagada: '#22c55e', pendiente: '#f59e0b', parcial: '#f59e0b', por_crear: '#38bdf8', gracia: '#64748b',
    en_plan: '#a78bfa', en_pago: '#ef6b6b', pronto_pago: '#f59e0b', no_exigible: '#64748b', anulada: '#64748b'
};

function pmAnioActual() {
    const ah = new Date();
    ah.setMinutes(ah.getMinutes() + ah.getTimezoneOffset() - 300);   // hora de Lima
    return ah.getFullYear();
}

function pmReset() { _pm = null; _pmCol = null; _pmAnio = null; _pmAbierto = false; }

function pmEsc(t) { return String(t == null ? '' : t).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;'); }

async function pmAbrir(anio) {
    if (!colActual) return;
    _pmAbierto = true;
    await pmCargar(colActual.id, anio || _pmAnio || (pmAnioActual() + 1));
}

function pmCerrar() { _pmAbierto = false; renderDeudas(); }

async function pmCargar(id, anio) {
    _pmAnio = parseInt(anio, 10); _pmCol = id; _pmCargando = true; _pm = null;
    renderDeudas();
    try {
        const r = await fetch(`${API}/meses/${id}?anio=${_pmAnio}`);
        const d = await r.json().catch(() => null);
        if (!colActual || colActual.id !== id || _pmAnio !== parseInt(anio, 10)) return;   // otra pantalla
        _pm = r.ok ? d : { disponible: false, motivo: (d && d.detail) || 'No se pudo consultar los meses', meses: [] };
    } catch (e) {
        _pm = { disponible: false, motivo: 'Error de conexión al consultar los meses', meses: [] };
    }
    _pmCargando = false;
    renderDeudas();
}

// Un mes de un paquete de Pronto Pago preparado va como «cuota_mes»: el servidor libera el paquete y lo cobra a precio normal.
function pmDeuda(m) { return m.deuda_id && m.estado !== 'pronto_pago' ? m.deuda_id : null; }

function pmEnCarrito(m) {
    if (pmDeuda(m)) return carrito.some(x => x.tipo === 'deuda' && x.deuda_id === m.deuda_id);
    return carrito.some(x => x.tipo === 'cuota_mes' && x.anio === _pmAnio && x.mes === m.mes);
}

function pmQuitar(m) {
    carrito = carrito.filter(x => !(pmDeuda(m) ? (x.tipo === 'deuda' && x.deuda_id === m.deuda_id)
                                              : (x.tipo === 'cuota_mes' && x.anio === _pmAnio && x.mes === m.mes)));
}

function pmAgregar(m) {
    if (pmEnCarrito(m)) return;
    if (m.estado === 'pronto_pago') toast(`${m.etiqueta}: al cobrarlo suelto se libera el paquete de Pronto Pago y se cobra a precio normal`, 'warn');
    if (pmDeuda(m)) {
        carrito.push({ tipo: 'deuda', deuda_id: m.deuda_id, descripcion: `Cuota Ordinaria ${m.etiqueta} ${m.periodo}`,
                       monto: m.saldo, saldo: m.saldo });
    } else {
        carrito.push({ tipo: 'cuota_mes', anio: _pmAnio, mes: m.mes, descripcion: `Cuota Ordinaria ${m.etiqueta}`,
                       monto: _pm.precio, saldo: _pm.precio });
    }
}

function pmTog(mes) {
    if (!_pm || _pmCol !== (colActual && colActual.id)) return;
    const m = (_pm.meses || []).find(x => x.mes === mes);
    if (!m) return;
    if (!m.seleccionable) { toast(`${m.etiqueta}: ${m.texto}`, 'warn'); return; }
    if (pmEnCarrito(m)) pmQuitar(m); else pmAgregar(m);
    renderDeudas(); renderCarrito();
}

function pmTodos() {
    if (!_pm) return;
    const libres = (_pm.meses || []).filter(m => m.seleccionable);
    const todos = libres.length && libres.every(pmEnCarrito);
    libres.forEach(m => todos ? pmQuitar(m) : pmAgregar(m));
    renderDeudas(); renderCarrito();
}

function pmHtml() {
    if (!colActual) return '';
    const sig = pmAnioActual() + 1;
    const caja = 'border:1px solid rgba(56,189,248,.3);background:rgba(56,189,248,.06);margin-bottom:10px';
    if (!_pmAbierto || _pmCol !== colActual.id) {
        return `<div class="section-box" style="${caja};display:flex;gap:6px;align-items:center;flex-wrap:wrap">
            <span style="flex:1;min-width:160px;font-size:12px;color:#94a3b8">📅 Pagar cualquier mes y año</span>
            <button class="btn-sel-all" style="margin:0" onclick="pmAbrir(${sig})">Adelantar cuotas ${sig}</button>
            <button class="btn-sel-all" style="margin:0" onclick="pmAbrir(${pmAnioActual()})">Elegir año y meses</button>
        </div>`;
    }
    const act = pmAnioActual();
    let anios = '';
    for (let a = act - 6; a <= act + 10; a++) anios += `<option value="${a}"${a === _pmAnio ? ' selected' : ''}>${a}</option>`;
    const cab = `<div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap;margin-bottom:8px">
            <span style="flex:1;min-width:140px;font-size:12px;font-weight:700;color:#38bdf8">📅 Pagar meses de</span>
            <select onchange="pmCargar(${colActual.id}, this.value)" style="padding:5px;background:#1e293b;border:1px solid #334155;border-radius:4px;color:#e2e8f0;font-size:12px">${anios}</select>
            <button class="btn-sel-all" style="margin:0" onclick="pmCerrar()">Cerrar</button>
        </div>`;
    if (_pmCargando || !_pm) return `<div class="section-box" style="${caja}">${cab}<div style="font-size:12px;color:#94a3b8">⏳ Consultando…</div></div>`;
    const avisos = [];
    if (_pm.aviso) avisos.push(`<div style="font-size:11px;color:#f59e0b;margin-bottom:6px">⚠ ${pmEsc(_pm.aviso)}</div>`);
    if (_pm.pronto_pago && _pm.pronto_pago.aviso) avisos.push(`<div style="font-size:11px;color:#f59e0b;margin-bottom:6px">🎯 ${pmEsc(_pm.pronto_pago.aviso)}</div>`);
    if (!_pm.meses || !_pm.meses.length) {
        return `<div class="section-box" style="${caja}">${cab}${avisos.join('')}<div style="font-size:12px;color:#f59e0b">ℹ ${pmEsc(_pm.motivo || 'No hay meses para cobrar.')}</div></div>`;
    }
    const chips = _pm.meses.map(m => {
        const dentro = pmEnCarrito(m);
        const col = PM_COLOR[m.estado] || '#94a3b8';
        const monto = m.seleccionable && m.saldo != null ? `S/ ${parseFloat(m.saldo).toFixed(2)}` : '';
        return `<div onclick="pmTog(${m.mes})" title="${pmEsc(m.etiqueta + ': ' + m.texto)}"
                    style="cursor:${m.seleccionable ? 'pointer' : 'not-allowed'};border-radius:6px;padding:6px 4px;text-align:center;
                           border:1px solid ${dentro ? '#38bdf8' : 'rgba(255,255,255,.08)'};
                           background:${dentro ? 'rgba(56,189,248,.18)' : 'rgba(0,0,0,.2)'};opacity:${m.seleccionable || m.estado === 'pagada' ? 1 : .6}">
                    <div style="font-size:12px;font-weight:700;color:#e2e8f0">${dentro ? '✓ ' : ''}${PM_MES_CORTO[m.mes]}</div>
                    <div style="font-size:10px;color:${col}">${pmEsc(m.estado === 'por_crear' ? 'por pagar' : m.estado.replace('_', ' '))}</div>
                    <div style="font-size:10px;color:#94a3b8">${monto}</div>
                </div>`;
    }).join('');
    const libres = _pm.meses.filter(m => m.seleccionable).length;
    const pie = libres
        ? `<button class="btn-sel-all" style="margin-top:8px" onclick="pmTodos()">Todos los meses por pagar de ${_pmAnio} (${libres})</button>`
        : `<div style="font-size:11px;color:#94a3b8;margin-top:8px">ℹ ${pmEsc(_pm.motivo || 'No quedan meses por cobrar.')}</div>`;
    return `<div class="section-box" style="${caja}">${cab}${avisos.join('')}
        <div style="display:grid;grid-template-columns:repeat(6,1fr);gap:4px">${chips}</div>
        <div style="font-size:10px;color:#64748b;margin-top:6px">Toque un mes para agregarlo o quitarlo del cobro. «Por pagar» = se crea al cobrar (S/ ${parseFloat(_pm.precio || 0).toFixed(2)}). Toque un mes no disponible para ver por qué.</div>
        ${pie}
    </div>`;
}

/* ══════════════════════════════════════════════════
   CATÁLOGO DE CONCEPTOS
   ══════════════════════════════════════════════════ */
async function cargarCats() {
    try {
        const r = await fetch(`${API}/categorias`);
        const c = await r.json();
        document.getElementById('catsGrid').innerHTML =
            `<span class="cat-chip active" onclick="filtCat(null,this)">Todos</span>` +
            c.map(x => `<span class="cat-chip" onclick="filtCat('${x.codigo}',this)">${x.nombre} (${x.total})</span>`).join('');
    } catch (e) { /* silencioso */ }
}

async function cargarConceptos(cat) {
    try {
        let u = `${API}/conceptos`;
        if (cat) u += `?categoria=${cat}`;
        const r = await fetch(u);
        conceptosDisp = await r.json();
        document.getElementById('cntConceptos').textContent = conceptosDisp.length;
        renderConc();
    } catch (e) { /* silencioso */ }
}

function filtCat(c, el) {
    catActiva = c;
    document.querySelectorAll('.cat-chip').forEach(x => x.classList.remove('active'));
    if (el) el.classList.add('active');
    cargarConceptos(c);
}

function renderConc() {
    document.getElementById('concLista').innerHTML = conceptosDisp.map(c => `<div class="concepto-row" onclick="addConc(${c.id})">
        <div><div class="c-nombre">${c.nombre_corto || c.nombre}</div><div class="c-cat">${c.categoria}${c.maneja_stock ? ` · Stock: ${c.stock_actual}` : ''}</div></div>
        <div class="c-precio">${c.monto_base > 0 ? `S/ ${c.monto_base.toFixed(2)}` : 'Variable'}</div>
    </div>`).join('');
}

function addConc(id) {
    const c = conceptosDisp.find(x => x.id === id);
    if (!c) return;
    if (c.requiere_colegiado && !colActual) { toast('Selecciona un colegiado', 'err'); return; }
    let m = c.monto_base;
    if (c.permite_monto_libre || m === 0) {
        cajaModal.monto(`Monto para "${c.nombre}"`, m > 0 ? m : '', (val) => {
            if (val === null || isNaN(val) || val <= 0) {
                if (val !== null) toast('Monto inválido', 'err');
                return;
            }
            carrito.push({ tipo: 'concepto', concepto_id: c.id, descripcion: c.nombre_corto || c.nombre, cantidad: 1, monto_unitario: val, monto: val });
            renderCarrito();
            toast(`${c.nombre_corto || c.nombre} agregado`, 'ok');
        });
        return;
    }
    carrito.push({ tipo: 'concepto', concepto_id: c.id, descripcion: c.nombre_corto || c.nombre, cantidad: 1, monto_unitario: m, monto: m });
    renderCarrito();
    toast(`${c.nombre_corto || c.nombre} agregado`, 'ok');
}


/* ══════════════════════════════════════════════════
   CARRITO
   ══════════════════════════════════════════════════ */
function renderCarrito() {
    const t = carrito.reduce((s, i) => s + (parseFloat(i.monto) || 0), 0);
    document.getElementById('cartCnt').textContent = carrito.length;
    document.getElementById('cartTot').textContent = t.toFixed(2);
    if (typeof mixtoActivo !== 'undefined' && mixtoActivo) mixtoRecalcular();
    document.getElementById('btnMonto').textContent = `S/ ${t.toFixed(2)}`;
    document.getElementById('btnCobrar').disabled = !carrito.length || t <= 0;
    const fb = document.getElementById('fabBadge');
    if (carrito.length) { fb.style.display = 'block'; fb.textContent = carrito.length; }
    else fb.style.display = 'none';
    if (!carrito.length) {
        document.getElementById('cartBody').innerHTML = '<div class="cart-empty"><div class="cart-empty-icon">🛒</div>Selecciona deudas o conceptos<br>para agregar al cobro</div>';
        return;
    }
    const ppEnCarrito = carrito.filter(x => x.tipo === 'deuda' && ppEsPaquete(x.deuda_id));
    let ppPintado = false;
    document.getElementById('cartBody').innerHTML = carrito.map((x, i) => {
        if (x.tipo === 'deuda' && ppEsPaquete(x.deuda_id)) {
            // Tanda 48: el paquete de todo el año en UNA línea; se quita entero (traba solo de pantalla).
            if (ppPintado) return '';
            ppPintado = true;
            const tot = ppEnCarrito.reduce((s, z) => s + (parseFloat(z.monto) || 0), 0);
            return `<div class="cart-item">
                <div class="ci-info"><div class="ci-name">Pronto pago ${_pp.anio} — paquete de ${ppEnCarrito.length} cuota${ppEnCarrito.length === 1 ? '' : 's'}</div><div class="ci-type" style="color:#f59e0b">Todo el año · ${_pp.pct}% de descuento · monto fijo</div></div>
                <div class="ci-amt">S/ ${tot.toFixed(2)}</div>
                <button class="ci-rm" onclick="rmItem(${i})">✕</button>
            </div>`;
        }
        if (x.tipo === 'deuda' && _ppIds.has(x.deuda_id)) {
            // Tanda 45: cuota de pronto pago — monto fijo (traba solo de pantalla).
            return `<div class="cart-item">
                <div class="ci-info"><div class="ci-name">${x.descripcion}</div><div class="ci-type" style="color:#f59e0b">Pronto pago · monto fijo</div></div>
                <div class="ci-amt">S/ ${parseFloat(x.monto).toFixed(2)}</div>
                <button class="ci-rm" onclick="rmItem(${i})">✕</button>
            </div>`;
        }
        if (x.tipo === 'deuda') {
            // zClaude-96: pago parcial — input editable + saldo total como referencia.
            const saldo = parseFloat(x.saldo || x.monto).toFixed(2);
            const valor = parseFloat(x.monto).toFixed(2);
            return `<div class="cart-item">
                <div class="ci-info">
                    <div class="ci-name">${x.descripcion}</div>
                    <div class="ci-type" style="display:flex;align-items:center;gap:6px;margin-top:4px">
                        <span style="color:#94a3b8;font-size:11px">S/</span>
                        <input type="number" step="0.01" min="0.01" max="${saldo}"
                               value="${valor}"
                               onchange="setMontoDeuda(${i}, this.value)"
                               onkeyup="setMontoDeuda(${i}, this.value)"
                               style="width:80px;padding:4px 6px;background:#1e293b;border:1px solid #334155;
                                      border-radius:4px;color:#e2e8f0;font-size:13px;font-weight:600;text-align:right">
                        <span style="color:#64748b;font-size:11px">de S/${saldo}</span>
                    </div>
                </div>
                <button class="ci-rm" onclick="rmItem(${i})">✕</button>
            </div>`;
        }
        if (x.tipo === 'cuota_mes') {
            // Tanda 52: mes que todavía no existe — se crea y se cobra en la misma operación; se cobra completo.
            return `<div class="cart-item">
                <div class="ci-info"><div class="ci-name">${x.descripcion}</div><div class="ci-type" style="color:#38bdf8">Mes nuevo · se crea al cobrar · monto completo</div></div>
                <div class="ci-amt">S/ ${parseFloat(x.monto).toFixed(2)}</div>
                <button class="ci-rm" onclick="rmItem(${i})">✕</button>
            </div>`;
        }
        // Conceptos / otros: monto fijo (sin pago parcial).
        return `<div class="cart-item">
            <div class="ci-info"><div class="ci-name">${x.descripcion}</div><div class="ci-type">Concepto</div></div>
            <div class="ci-amt">S/ ${parseFloat(x.monto).toFixed(2)}</div>
            <button class="ci-rm" onclick="rmItem(${i})">✕</button>
        </div>`;
    }).join('');
}

function setMontoDeuda(i, valStr) {
    const item = carrito[i];
    if (!item || item.tipo !== 'deuda') return;
    if (_ppIds.has(item.deuda_id)) return;   // tanda 45: pronto pago, monto fijo
    let val = parseFloat(valStr);
    if (isNaN(val) || val < 0) val = 0;
    const max = parseFloat(item.saldo || item.monto);
    if (val > max) val = max;
    item.monto = val;
    // Recalcular total sin re-render del input (para no perder el foco).
    const t = carrito.reduce((s, x) => s + (parseFloat(x.monto) || 0), 0);
    document.getElementById('cartTot').textContent = t.toFixed(2);
    document.getElementById('btnMonto').textContent = `S/ ${t.toFixed(2)}`;
    document.getElementById('btnCobrar').disabled = !carrito.length || t <= 0;
}

function rmItem(i) {
    const x = carrito[i];
    if (x && x.tipo === 'deuda' && ppEsPaquete(x.deuda_id)) { ppTogPaquete(); return; }   // tanda 48: sale el paquete entero
    carrito.splice(i, 1);
    if (x.tipo === 'deuda' || x.tipo === 'cuota_mes') renderDeudas();
    renderCarrito();
}

function toggleCart() {
    document.getElementById('panelRight').classList.toggle('open');
}


/* ══════════════════════════════════════════════════
   MÉTODO DE PAGO / COMPROBANTE / FORMA PAGO
   ══════════════════════════════════════════════════ */
function requiereReferencia(m) { return METODOS_REQ_REF.includes(m); }

function setMetodo(m) {
    metodo = m;
    document.querySelectorAll('.m-btn').forEach(b => b.classList.toggle('active', b.dataset.m === m));
    const r = document.getElementById('refInput');
    const hint = document.getElementById('refHint');
    r.classList.remove('error');
    hint.classList.remove('visible');
    if (m !== 'efectivo') {
        r.classList.add('visible');
        r.placeholder = REF_PLACEHOLDERS[m] || 'Nro. de operación / voucher';
        r.focus();
    } else {
        // Efectivo: no hay N° de operación. Enfocar el campo Descripción/detalle
        // (inputObservacion, siempre visible, se envía como `observaciones` — NO como
        // referencia_pago) para que la cajera escriba ahí (ej. nombre del equipo).
        r.classList.remove('visible');
        r.value = '';
        const obsEl = document.getElementById('inputObservacion');
        if (obsEl) obsEl.focus();
    }
}

/* ── Pago mixto: varios medios en una operación (una boleta por el total) ── */
let mixtoActivo = false;
const MEDIOS_MIXTO = [
    ['efectivo', '💵 Efectivo'], ['tarjeta', '💳 Tarjeta'], ['yape', '📱 Yape'],
    ['plin', '📱 Plin'], ['transferencia', '🏦 Transferencia'],
];

function _mixtoTotalCarrito() { return carrito.reduce((s, i) => s + i.monto, 0); }

function toggleMixto() {
    mixtoActivo = !!document.getElementById('mixtoToggle')?.checked;
    const ed = document.getElementById('mixtoEditor');
    if (ed) ed.style.display = mixtoActivo ? 'block' : 'none';
    // Excluyentes: mixto ON desactiva el medio único de arriba y su N° de operacion.
    document.querySelectorAll('.m-btn').forEach(b => {
        b.disabled = mixtoActivo;
        b.style.opacity = mixtoActivo ? '0.4' : '';
        b.style.pointerEvents = mixtoActivo ? 'none' : '';
    });
    const rIn = document.getElementById('refInput');
    if (mixtoActivo) {
        if (rIn) { rIn.disabled = true; rIn.classList.remove('visible', 'error'); }
        document.getElementById('refHint')?.classList.remove('visible');
    } else {
        if (rIn) rIn.disabled = false;
        setMetodo(metodo);  // restaurar el estado visual del medio único
    }
    if (mixtoActivo && !document.querySelectorAll('#mixtoRows .mixto-fila').length) mixtoAgregarFila();
    mixtoRecalcular();
}

function mixtoAgregarFila() {
    const cont = document.getElementById('mixtoRows');
    if (!cont) return;
    const div = document.createElement('div');
    div.className = 'mixto-fila';
    div.style.cssText = 'display:flex;gap:6px;align-items:center;margin-bottom:6px;';
    const opts = MEDIOS_MIXTO.map(m => `<option value="${m[0]}">${m[1]}</option>`).join('');
    div.innerHTML =
        `<select class="mixto-metodo" style="flex:1;padding:6px;background:#0f172a;color:#e2e8f0;border:1px solid #334155;border-radius:6px;font-size:12px;">${opts}</select>` +
        `<input type="number" step="0.01" min="0" class="mixto-monto" placeholder="0.00" style="width:90px;padding:6px;background:#0f172a;color:#e2e8f0;border:1px solid #334155;border-radius:6px;font-size:12px;">` +
        `<button type="button" class="mixto-quitar" title="Quitar" style="background:transparent;border:none;color:#f87171;cursor:pointer;font-size:16px;">×</button>`;
    cont.appendChild(div);
    div.querySelector('.mixto-monto').addEventListener('input', mixtoRecalcular);
    div.querySelector('.mixto-quitar').addEventListener('click', () => { div.remove(); mixtoRecalcular(); });
    mixtoRecalcular();
}

function mixtoLeerMedios() {
    return Array.from(document.querySelectorAll('#mixtoRows .mixto-fila')).map(f => ({
        metodo: f.querySelector('.mixto-metodo').value,
        monto: parseFloat(f.querySelector('.mixto-monto').value) || 0,
    })).filter(m => m.monto > 0);
}

function mixtoRecalcular() {
    const total = _mixtoTotalCarrito();
    const asignado = mixtoLeerMedios().reduce((s, m) => s + m.monto, 0);
    const el = document.getElementById('mixtoResumen');
    if (el) {
        const ok = total > 0 && Math.abs(asignado - total) < 0.01;
        el.textContent = `Asignado S/ ${asignado.toFixed(2)} / Total S/ ${total.toFixed(2)}` + (ok ? ' ✓' : '');
        el.style.color = ok ? '#22c55e' : '#94a3b8';
    }
}

function mixtoReset() {
    mixtoActivo = false;
    const t = document.getElementById('mixtoToggle'); if (t) t.checked = false;
    const rows = document.getElementById('mixtoRows'); if (rows) rows.innerHTML = '';
    const ed = document.getElementById('mixtoEditor'); if (ed) ed.style.display = 'none';
    mixtoRecalcular();
}

function setComp(t) {
    tipoComp = t;
    document.querySelectorAll('.comp-btn').forEach(b => b.classList.toggle('active', b.dataset.c === t));
    const ff = document.getElementById('facturaFields');
    if (t === '01') {
        ff.classList.add('active');
        document.getElementById('ffRuc').focus();
    } else {
        ff.classList.remove('active');
    }
}

function setFormaPago(fp) {
    formaPago = fp;
    document.querySelectorAll('.pago-btn').forEach(b => b.classList.toggle('active', b.dataset.fp === fp));
}

async function buscarRuc() {
    const ruc = document.getElementById('ffRuc').value.trim();
    if (ruc.length !== 11) { toast('RUC debe tener 11 dígitos', 'err'); return; }
    const btn = document.getElementById('ffBuscarRuc');
    btn.disabled = true; btn.textContent = '⏳';
    try {
        const r = await fetch(`${API}/consulta-ruc/${ruc}`);
        if (r.ok) {
            const d = await r.json();
            if (d.razon_social) {
                document.getElementById('ffRazonSocial').value = d.razon_social;
                document.getElementById('ffDireccion').value = d.direccion || '';
                toast('RUC encontrado', 'ok');
            } else { toast('RUC no encontrado', 'err'); }
        } else { toast('Error consultando RUC', 'err'); }
    } catch (e) { toast('Error de conexión', 'err'); }
    btn.disabled = false; btn.textContent = '🔍 Buscar';
}

/* ── Autoconsulta RUC/DNI por longitud (anti-rebote: no repetir el mismo número) ──
   FACTURA: 11 dígitos → RUC. BOLETA: 8 dígitos → DNI. El botón 🔍 Buscar queda como
   respaldo manual. El sub-caso "boleta + 11 dígitos (RUC)" NO está cableado aquí
   (el campo de boleta va a DNI de 8 y el backend de boleta usa cliente_dni). */
let _ultimoRucAuto = '';
let _ultimoDniAuto = '';

function ffRucInput(el) {
    el.value = el.value.replace(/\D/g, '').slice(0, 11);
    const v = el.value;
    if (tipoComp === '01' && v.length === 11) {
        if (v !== _ultimoRucAuto) { _ultimoRucAuto = v; buscarRuc(); }   // dispara UNA vez
    } else {
        _ultimoRucAuto = '';   // si baja de 11, permite re-disparar al volver a 11
    }
}

async function buscarDni() {
    const el = document.getElementById('caja-publico-dni');
    if (!el) return;
    const dni = el.value.trim();
    if (dni.length !== 8 || dni === '99999999') return;   // 99999999 = "VARIOS", no consultar
    try {
        const r = await fetch(`${API}/consulta-dni/${dni}`);
        if (r.ok) {
            const d = await r.json();
            if (d.nombre) {
                const nom = document.getElementById('caja-publico-nombres');
                if (nom) nom.value = d.nombre.toUpperCase();
                toast('DNI encontrado', 'ok');
                cajaPublicoValidar();
            } else { toast('DNI no encontrado', 'err'); }
        }
    } catch (e) { /* silencioso: el nombre queda editable a mano */ }
}


/* ══════════════════════════════════════════════════
   TABS
   ══════════════════════════════════════════════════ */
function cambiarTab(t) {
    tabAct = t;
    document.querySelectorAll('.tab').forEach(b => b.classList.toggle('active', b.dataset.t === t));
    document.getElementById('panelDeudas').style.display = t === 'deudas' ? 'block' : 'none';
    document.getElementById('panelCatalogo').style.display = t === 'catalogo' ? 'block' : 'none';
    document.getElementById('panelEgresos').style.display = t === 'egresos' ? 'block' : 'none';
    document.getElementById('panelHistorial').style.display = t === 'historial' ? 'block' : 'none';
    document.getElementById('panelComprobantes').style.display = t === 'comprobantes' ? 'block' : 'none';
    document.getElementById('panelGenerador').style.display    = t === 'generador'     ? 'block' : 'none';
    
    if (t === 'generador') { genPoblarAnios(); cargarResumenFraccionamientos(); }   // tanda 52: años libres
    if (t === 'egresos') cargarEgresos();
    if (t === 'historial') {
        if (!document.getElementById('histFecha').value) {
            const ah = new Date();
            ah.setMinutes(ah.getMinutes() - ah.getTimezoneOffset() - 300);
            document.getElementById('histFecha').value = ah.toISOString().split('T')[0];
        }
        cargarHistorial();
    }
    if (t === 'comprobantes' && !document.getElementById('compLista').querySelector('.comp-row')) {
        buscarComprobantes();
    }
}


/* ══════════════════════════════════════════════════
   COBRO — Confirmar / Ejecutar
   ══════════════════════════════════════════════════ */
function confirmarCobro() {
    if (!carrito.length) return;

    // Validar N° operación obligatorio (NO en mixto: usa su propio desglose,
    // no el medio único de arriba).
    if (!mixtoActivo && requiereReferencia(metodo)) {
        const ref = document.getElementById('refInput').value.trim();
        if (!ref) {
            const refEl = document.getElementById('refInput');
            const hintEl = document.getElementById('refHint');
            refEl.classList.add('error');
            hintEl.classList.add('visible');
            refEl.focus();
            toast(`Ingresa el N° de operación para ${metodo.charAt(0).toUpperCase() + metodo.slice(1)}`, 'err');
            return;
        }
    }

    // Validar datos de Factura
    if (tipoComp === '01') {
        const ruc = document.getElementById('ffRuc').value.trim();
        const razon = document.getElementById('ffRazonSocial').value.trim();
        if (!ruc || ruc.length !== 11) {
            document.getElementById('ffRuc').classList.add('error');
            document.getElementById('ffRuc').focus();
            toast('Ingresa un RUC válido (11 dígitos)', 'err');
            return;
        }
        document.getElementById('ffRuc').classList.remove('error');
        if (!razon) {
            document.getElementById('ffRazonSocial').classList.add('error');
            document.getElementById('ffRazonSocial').focus();
            toast('Ingresa la Razón Social', 'err');
            return;
        }
        document.getElementById('ffRazonSocial').classList.remove('error');
    }

    const t = carrito.reduce((s, i) => s + i.monto, 0);
    const ref = document.getElementById('refInput').value.trim();
    const fpLabel = formaPago === 'credito' ? '📅 Crédito' : '💵 Contado';
    let clienteLabel = colActual ? colActual.apellidos_nombres : 'Público general';
    if (tipoComp === '01') {
        clienteLabel = document.getElementById('ffRazonSocial').value.trim() + ' (RUC: ' + document.getElementById('ffRuc').value.trim() + ')';
    }
    document.getElementById('mTotal').textContent = `S/ ${t.toFixed(2)}`;
    const metodoDetalle = mixtoActivo
        ? mixtoLeerMedios().map(m => `${m.metodo} S/ ${(m.monto || 0).toFixed(2)}`).join(' + ')
        : `${metodo}${ref ? ' · Op: ' + ref : ''}`;
    document.getElementById('mDetail').innerHTML = `
        <div><span>Cliente:</span><span>${clienteLabel}</span></div>
        <div><span>Items:</span><span>${carrito.length}</span></div>
        <div><span>Método:</span><span>${metodoDetalle}</span></div>
        <div><span>Comprobante:</span><span>${tipoComp === '01' ? 'Factura' : 'Boleta'} · ${fpLabel}</span></div>`;
    document.getElementById('modalConfirm').classList.add('active');
    cajaConfigurarPublicoGeneral();  // zClaude-98a

    const txtObs = document.getElementById('inputObservacion');
    const counter = document.getElementById('obsCounter');
    if (txtObs && counter) {
        txtObs.value = '';
        counter.textContent = '0';
        txtObs.oninput = () => { counter.textContent = txtObs.value.length; };
    }
    // Pago mixto: NO resetear aquí — destruía el desglose antes de ejecutarCobro().
    // El reset se hace al iniciar un cobro nuevo (tras cobro exitoso).
}

function cerrarModal() {
    document.getElementById('modalConfirm').classList.remove('active');
}

// ── zClaude-98a: datos del cliente para boleta a Público general ──────────────
// Aplica solo cuando NO hay colegiado y el comprobante es boleta (no factura).
function cajaEsPublicoBoleta() {
    return !colActual && tipoComp !== '01';
}

function cajaConfigurarPublicoGeneral() {
    const bloque = document.getElementById('caja-publico-datos');
    if (!bloque) return;
    if (cajaEsPublicoBoleta()) {
        bloque.style.display = 'block';
        const dni = document.getElementById('caja-publico-dni');
        const nom = document.getElementById('caja-publico-nombres');
        if (dni && !dni.value) dni.value = '99999999';
        if (nom && !nom.value) nom.value = 'VARIOS';
        cajaPublicoValidar();
    } else {
        bloque.style.display = 'none';
    }
}

function cajaPublicoDniInput(el) {
    el.value = el.value.replace(/\D/g, '').slice(0, 8);
    if (el.value === '99999999') {
        const n = document.getElementById('caja-publico-nombres');
        if (n && n.value.trim() === '') n.value = 'VARIOS';
    }
    // Boleta: al llegar EXACTAMENTE a 8 dígitos (DNI real), autoconsulta una sola vez.
    if (el.value.length === 8 && el.value !== '99999999') {
        if (el.value !== _ultimoDniAuto) { _ultimoDniAuto = el.value; buscarDni(); }
    } else {
        _ultimoDniAuto = '';
    }
    cajaPublicoValidar();
}

function cajaPublicoNombresInput(el) {
    el.value = el.value.toUpperCase();
    cajaPublicoValidar();
}

function cajaPublicoValidar() {
    const dniInput = document.getElementById('caja-publico-dni');
    const nombresInput = document.getElementById('caja-publico-nombres');
    const errorBox = document.getElementById('caja-publico-error');
    if (!dniInput || !nombresInput) return true;

    const dni = dniInput.value.trim();
    const nombres = nombresInput.value.trim();
    let error = null;

    if (!/^\d{8}$/.test(dni)) {
        error = 'DNI debe tener exactamente 8 dígitos numéricos';
    } else if (dni !== '99999999' && nombres.length < 3) {
        error = 'Apellidos y Nombres obligatorios cuando el DNI es real (mín. 3 caracteres)';
    }

    if (error) {
        if (errorBox) { errorBox.textContent = '⚠️ ' + error; errorBox.style.display = 'block'; }
        return false;
    }
    if (errorBox) errorBox.style.display = 'none';
    return true;
}

function _construirPayloadCobro() {
    if (!carrito.length) return null;
    const total = carrito.reduce((s, i) => s + i.monto, 0);
    const ref = document.getElementById('refInput').value.trim();
    const obs = (document.getElementById('inputObservacion')?.value || '').trim() || null;
    const payload = {
        colegiado_id: colActual?.id || null,
        items: carrito.map(i => ({
            tipo: i.tipo, deuda_id: i.deuda_id || null, concepto_id: i.concepto_id || null,
            descripcion: i.descripcion, cantidad: i.cantidad || 1,
            monto_unitario: i.monto_unitario || i.monto, monto_total: i.monto,
            anio: i.anio || null, mes: i.mes || null   // tanda 52: «cuota_mes»
        })),
        total, metodo_pago: metodo, referencia_pago: ref || null,
        observaciones: obs,
        tipo_comprobante: tipoComp, forma_pago: formaPago
    };
    // Pago mixto: validar el desglose y adjuntarlo (metodo_pago='mixto').
    if (mixtoActivo) {
        const medios = mixtoLeerMedios();
        const suma = medios.reduce((s, m) => s + m.monto, 0);
        if (medios.length < 1) { toast('Agrega al menos un medio de pago', 'err'); return null; }
        if (Math.abs(suma - total) > 0.01) {
            toast(`El desglose (S/ ${suma.toFixed(2)}) no suma el total (S/ ${total.toFixed(2)})`, 'err');
            return null;
        }
        payload.medios = medios;
        payload.metodo_pago = 'mixto';
    }
    if (tipoComp === '01') {
        payload.cliente_ruc = document.getElementById('ffRuc').value.trim();
        payload.cliente_razon_social = document.getElementById('ffRazonSocial').value.trim();
        payload.cliente_direccion = document.getElementById('ffDireccion').value.trim();
    } else if (cajaEsPublicoBoleta()) {  // zClaude-98a
        const dni = document.getElementById('caja-publico-dni')?.value.trim();
        const nom = document.getElementById('caja-publico-nombres')?.value.trim();
        if (dni) payload.cliente_dni = dni;
        if (nom) payload.cliente_nombres = nom;
    }
    return payload;
}

async function solicitarPreview() {
    const payload = _construirPayloadCobro();
    if (!payload) {
        toast('Agrega items antes de generar la vista previa', 'err');
        return;
    }

    const btn = document.getElementById('mbtnPreview');
    const textoOriginal = btn.textContent;
    btn.disabled = true;
    btn.textContent = '⏳ Generando...';

    // Pre-abrir ventana ANTES del fetch (mantiene contexto de click → reduce
    // bloqueos en navegadores estándar). Si falla, haremos fallback a descarga.
    const win = window.open('', '_blank');
    if (win) {
        win.document.write('<html><body style="margin:0;font-family:sans-serif;padding:24px;color:#555">Generando vista previa…</body></html>');
    }

    try {
        const r = await fetch(`${API}/cobrar/preview`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload),
        });

        if (!r.ok) {
            let detalle = '';
            try { const err = await r.json(); detalle = err.detail || err.error || ''; } catch (_) {}
            if (win && !win.closed) win.close();
            toast(detalle || `Error ${r.status} al generar preview`, 'err');
            return;
        }

        const data = await r.json();
        if (!data.ok || !data.pdf_base64) {
            if (win && !win.closed) win.close();
            toast(data.error || 'No se pudo generar el PDF (respuesta vacía)', 'err');
            return;
        }

        // Construir blob desde base64
        const binary = atob(data.pdf_base64);
        const bytes = new Uint8Array(binary.length);
        for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
        const blob = new Blob([bytes], { type: 'application/pdf' });
        const url = URL.createObjectURL(blob);

        if (win && !win.closed) {
            win.location.href = url;
            toast('Vista previa generada. Revisa el PDF antes de confirmar.', 'ok');
        } else {
            // Popup bloqueado — fallback: descarga directa
            const a = document.createElement('a');
            a.href = url;
            a.download = data.nombre || 'preview_boleta.pdf';
            document.body.appendChild(a);
            a.click();
            document.body.removeChild(a);
            toast('PDF descargado (activa popups para verlo en pantalla)', 'info');
        }

        setTimeout(() => URL.revokeObjectURL(url), 60000);
    } catch (e) {
        if (win && !win.closed) win.close();
        toast('Error de conexión al generar preview', 'err');
    } finally {
        btn.disabled = false;
        btn.textContent = textoOriginal;
    }
}

async function ejecutarCobro() {
    // zClaude-98a: validar datos del cliente si es boleta a Público general
    if (cajaEsPublicoBoleta() && !cajaPublicoValidar()) {
        toast('Revisa los datos del cliente (DNI / Nombres)', 'err');
        return;
    }
    const obs = (document.getElementById('inputObservacion')?.value || '').trim() || null;
    // Pago mixto: validar el desglose ANTES de cerrar el modal (queda abierto si no cuadra).
    if (mixtoActivo) {
        const _tot = carrito.reduce((s, i) => s + i.monto, 0);
        const _med = mixtoLeerMedios();
        const _sum = _med.reduce((s, m) => s + m.monto, 0);
        if (_med.length < 1) { toast('Agrega al menos un medio de pago', 'err'); return; }
        if (Math.abs(_sum - _tot) > 0.01) {
            toast(`El desglose (S/ ${_sum.toFixed(2)}) no suma el total (S/ ${_tot.toFixed(2)})`, 'err');
            return;
        }
    }
    cerrarModal();
    const total = carrito.reduce((s, i) => s + i.monto, 0);
    const ref = document.getElementById('refInput').value.trim();
    const payload = {
        colegiado_id: colActual?.id || null,
        items: carrito.map(i => ({
            tipo: i.tipo, deuda_id: i.deuda_id || null, concepto_id: i.concepto_id || null,
            descripcion: i.descripcion, cantidad: i.cantidad || 1,
            monto_unitario: i.monto_unitario || i.monto, monto_total: i.monto,
            anio: i.anio || null, mes: i.mes || null   // tanda 52: «cuota_mes»
        })),
        total, metodo_pago: metodo, referencia_pago: ref || null,
        observaciones: obs,
        tipo_comprobante: tipoComp, forma_pago: formaPago
    };
    // Pago mixto: validar el desglose y adjuntarlo (metodo_pago='mixto').
    if (mixtoActivo) {
        const medios = mixtoLeerMedios();
        const suma = medios.reduce((s, m) => s + m.monto, 0);
        if (medios.length < 1) { toast('Agrega al menos un medio de pago', 'err'); return null; }
        if (Math.abs(suma - total) > 0.01) {
            toast(`El desglose (S/ ${suma.toFixed(2)}) no suma el total (S/ ${total.toFixed(2)})`, 'err');
            return null;
        }
        payload.medios = medios;
        payload.metodo_pago = 'mixto';
    }
    if (tipoComp === '01') {
        payload.cliente_ruc = document.getElementById('ffRuc').value.trim();
        payload.cliente_razon_social = document.getElementById('ffRazonSocial').value.trim();
        payload.cliente_direccion = document.getElementById('ffDireccion').value.trim();
    } else if (cajaEsPublicoBoleta()) {  // zClaude-98a
        const dni = document.getElementById('caja-publico-dni')?.value.trim();
        const nom = document.getElementById('caja-publico-nombres')?.value.trim();
        if (dni) payload.cliente_dni = dni;
        if (nom) payload.cliente_nombres = nom;
    }
    try {
        const r = await fetch(`${API}/cobrar`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) });
        const d = await r.json();
        if (d.success) {
            document.getElementById('successAmt').textContent = `S/ ${total.toFixed(2)}`;
            document.getElementById('successRef').textContent = `${metodo.toUpperCase()} ${ref ? '· Op: ' + ref : ''} · ${colActual?.apellidos_nombres || 'Público general'}`;

            const compEl = document.getElementById('successComp');
            const compNum = document.getElementById('successCompNum');
            const compLoading = document.getElementById('successCompLoading');
            const compActions = document.getElementById('successActions');
            const compPdf = document.getElementById('successCompPdf');
            const compErr = document.getElementById('successCompErr');
            compErr.textContent = '';
            lastCompPdfUrl = null;
            lastPaymentId = d.payment_id || null;

            if (d.comprobante_numero) {
                lastCompNumero = d.comprobante_numero;
                compNum.textContent = '📄 ' + d.comprobante_numero + (_esSandbox() ? ' · ' + ROTULO_SIMULADO : '');
                compEl.classList.add('active');
                if (d.comprobante_pdf && lastPaymentId) {
                    const proxyUrl = `${API}/comprobante/${lastPaymentId}/pdf`;
                    lastCompPdfUrl = proxyUrl;
                    compPdf.href = proxyUrl;
                    compLoading.style.display = 'none';
                    compActions.style.display = 'flex';
                    _t21Preparar(lastPaymentId);   // tanda 21
                } else if (lastPaymentId) {
                    compLoading.style.display = 'flex';
                    compActions.style.display = 'none';
                    startPdfPolling(lastPaymentId);
                }
            } else {
                compEl.classList.remove('active');
                if (!d.comprobante_emitido && d.comprobante_mensaje) {
                    compErr.textContent = d.comprobante_mensaje;
                    compEl.classList.add('active');
                    compLoading.style.display = 'none';
                    compActions.style.display = 'none';
                }
            }

            document.getElementById('successBg').classList.add('active');
            carrito = []; renderCarrito();
            mixtoReset();  // pago mixto: recién ahora (cobro nuevo), NO al confirmar
            if (colActual) { cargarDeudas(colActual.id); refrescarCabeceraCol(); }   // tanda 13: cabecera al día
            cargarResumen();

            // Limpiar campos
            document.getElementById('refInput').value = '';
            document.getElementById('refInput').classList.remove('error');
            document.getElementById('refHint').classList.remove('visible');
            document.getElementById('ffRuc').value = '';
            document.getElementById('ffRazonSocial').value = '';
            document.getElementById('ffDireccion').value = '';
            setComp('03');
            setFormaPago('contado');

            if (!d.comprobante_numero) { setTimeout(cerrarSuccess, 2500); }
        } else {
            // zClaude-97i: detail puede ser objeto (ej. DNI_FALTA) → mostrar mensaje.
            const msg = (d.detail && typeof d.detail === 'object')
                ? (d.detail.mensaje || d.detail.message || JSON.stringify(d.detail))
                : (d.detail || d.mensaje || d.message || 'Error');
            toast(msg, 'err');
            // Tanda 52: si el rechazo fue por un mes (pago en curso, paquete preparado…), el panel muestra el estado real.
            if (_pmAbierto && colActual && _pmCol === colActual.id) pmCargar(colActual.id, _pmAnio);
        }
    } catch (e) { toast('Error', 'err'); }
}

function cerrarSuccess() {
    stopPdfPolling();
    document.getElementById('successBg').classList.remove('active');
    document.getElementById('successComp').classList.remove('active');
    document.getElementById('successActions').style.display = 'none';
    document.getElementById('successCompLoading').style.display = 'none';
    document.getElementById('searchInput').focus();
}

document.addEventListener('DOMContentLoaded', () => {
    document.getElementById('successBg')?.addEventListener('click', e => {
        if (e.target.closest('.success-action-btn')) return;
        cerrarSuccess();
    });
});


/* ══════════════════════════════════════════════════
   POLLING PDF
   ══════════════════════════════════════════════════ */
function startPdfPolling(paymentId) {
    stopPdfPolling();
    let intentos = 0;
    const maxIntentos = 15;
    pdfPollTimer = setInterval(async () => {
        intentos++;
        try {
            const r = await fetch(`${API}/comprobante/${paymentId}`);
            if (r.ok) {
                const d = await r.json();
                // Tanda 19: rótulo SIMULADO también fuera del sandbox (p. ej. local con el simulador).
                const _cn = document.getElementById('successCompNum');
                if (_cn && _esRotuloSimulado(d.estado_label) && !_cn.textContent.includes(ROTULO_SIMULADO)) {
                    _cn.textContent += ' · ' + ROTULO_SIMULADO;
                }
                if (d.pdf_url) {
                    lastCompPdfUrl = d.pdf_url;
                    document.getElementById('successCompPdf').href = d.pdf_url;
                    document.getElementById('successCompLoading').style.display = 'none';
                    document.getElementById('successActions').style.display = 'flex';
                    _t21Preparar(paymentId);   // tanda 21
                    stopPdfPolling();
                    return;
                }
            }
        } catch (e) { /* silencioso */ }
        if (intentos >= maxIntentos) {
            stopPdfPolling();
            document.getElementById('successCompLoading').innerHTML = '⚠ PDF en proceso. Revisa en Historial.';
        }
    }, 2000);
}

function stopPdfPolling() {
    if (pdfPollTimer) { clearInterval(pdfPollTimer); pdfPollTimer = null; }
}


/* ══════════════════════════════════════════════════
   TANDA 21 — ENLACE PÚBLICO + WHATSAPP / EMAIL / COPIAR / COMPARTIR
   El enlace (/comprobante/<token>) abre el PDF sin sesión y vence a los 365 días.
   En sandbox/demo/local el texto lleva el rótulo SIMULADO y el PDF es el del
   simulador (marcado). «Compartir» (hoja del sistema) solo aparece donde el
   navegador tiene navigator.share, y comparte el MISMO enlace público.
   ══════════════════════════════════════════════════ */
let _t21Url = null, _t21Simulado = false, _t21Pid = null;

async function _t21Preparar(paymentId) {
    _t21Pid = paymentId; _t21Url = null; _t21Simulado = _esSandbox();
    _t21Botones();
    if (!paymentId) return;
    try {
        const r = await fetch(`${API}/comprobante/${paymentId}/enlace-publico`);
        if (r.ok) {
            const d = await r.json();
            if (_t21Pid !== paymentId) return;          // llegó tarde: ya es otro cobro
            if (d.ruta) _t21Url = location.origin + d.ruta;
            _t21Simulado = _t21Simulado || !!d.simulado;
        }
    } catch (e) { /* sin enlace: se comparte solo el texto */ }
    _t21Botones();
}

function _t21Texto(conEnlace = true) {
    const numero = lastCompNumero || 'Comprobante';
    let t = `${numero} — ${_inst().corto}\nTotal: ${document.getElementById('successAmt').textContent}`;
    if (_t21Simulado) t += `\n${ROTULO_SIMULADO}`;
    if (_t21Url && conEnlace) t += `\nVer comprobante: ${_t21Url}`;
    return t;
}

function _t21Telefono() {
    const tel = String((colActual && colActual.telefono) || '').replace(/\D/g, '');
    if (/^9\d{8}$/.test(tel)) return '51' + tel;
    if (/^519\d{8}$/.test(tel)) return tel;
    return '';   // sin número válido: WhatsApp deja elegir el contacto
}

function _t21Botones() {
    const texto = _t21Texto();
    const wa = document.getElementById('successWaBtn');
    const mail = document.getElementById('successMailBtn');
    if (wa) wa.href = 'https://wa.me/' + _t21Telefono() + '?text=' + encodeURIComponent(texto);
    if (mail) mail.href = 'mailto:' + encodeURIComponent((colActual && colActual.email) || '') +
        '?subject=' + encodeURIComponent((_t21Simulado ? '[SIMULADO] ' : '') + (lastCompNumero || 'Comprobante') + ' — ' + _inst().corto) +
        '&body=' + encodeURIComponent(texto);
    const nat = document.getElementById('successNativeShareBtn');
    if (nat) nat.style.display = (navigator && navigator.share) ? '' : 'none';
}

async function copiarEnlaceComprobanteCaja() {
    const valor = _t21Url ? (_t21Simulado ? `${_t21Url}\n${ROTULO_SIMULADO}` : _t21Url) : _t21Texto();
    try {
        await navigator.clipboard.writeText(valor);
    } catch (e) {
        const ta = document.createElement('textarea');
        ta.value = valor; document.body.appendChild(ta); ta.select();
        try { document.execCommand('copy'); } catch (e2) { /* sin portapapeles */ }
        document.body.removeChild(ta);
    }
    toast(_t21Url ? 'Enlace del comprobante copiado' : 'Sin enlace público: se copió el texto', 'ok');
}

async function compartirEnlaceComprobanteCaja() {
    if (!(navigator && navigator.share)) { copiarEnlaceComprobanteCaja(); return; }
    const datos = { title: (_t21Simulado ? '[SIMULADO] ' : '') + (lastCompNumero || 'Comprobante'), text: _t21Texto(false) };
    if (_t21Url) datos.url = _t21Url;
    try { await navigator.share(datos); } catch (e) { /* el usuario canceló */ }
}


/* ══════════════════════════════════════════════════
   COMPARTIR COMPROBANTE
   ══════════════════════════════════════════════════ */
async function compartirComprobante() {
    const numero = lastCompNumero || 'Comprobante';
    const pdfUrl = lastCompPdfUrl;
    const texto = `${numero} — ${_inst().corto}\nTotal: ${document.getElementById('successAmt').textContent}\n${pdfUrl || ''}`;
    if (navigator.share && pdfUrl) {
        try { await navigator.share({ title: numero, text: texto, url: pdfUrl }); return; }
        catch (e) { /* usuario canceló */ }
    }
    try {
        await navigator.clipboard.writeText(pdfUrl || texto);
        toast('Link copiado al portapapeles', 'ok');
    } catch (e) {
        const ta = document.createElement('textarea');
        ta.value = pdfUrl || texto;
        document.body.appendChild(ta); ta.select();
        document.execCommand('copy'); document.body.removeChild(ta);
        toast('Link copiado', 'ok');
    }
}

async function verComprobante(paymentId) {
    window.open(`${API}/comprobante/${paymentId}/pdf`, '_blank');
}


/* ══════════════════════════════════════════════════
   EGRESOS
   ══════════════════════════════════════════════════ */
async function cargarEgresos() {
    try {
        const r = await fetch(`${API}/egresos-actual?centro_costo_id=1`);
        renderEgr(await r.json());
    } catch (e) { /* silencioso */ }
}

function renderEgr(data) {
    const { egresos, totales } = data;
    document.getElementById('cntEgresos').textContent = egresos.length;
    const s = document.getElementById('egrSummary');
    if (egresos.length) {
        s.style.display = 'block';
        document.getElementById('egrTotEnt').textContent = `S/ ${totales.entregado.toFixed(2)}`;
        document.getElementById('egrTotFact').textContent = `S/ ${totales.facturado.toFixed(2)}`;
        document.getElementById('egrTotDev').textContent = `S/ ${totales.devuelto.toFixed(2)}`;
        const pr = document.getElementById('egrPendRow');
        if (totales.pendientes > 0) { pr.style.display = 'flex'; document.getElementById('egrPend').textContent = totales.pendientes; }
        else pr.style.display = 'none';
    } else s.style.display = 'none';

    const tl = { gasto: '🛒 Gasto', devolucion: '↩️ Devolución', retiro_fondo: '🏦 Retiro' };
    const l = document.getElementById('egrLista');
    if (!egresos.length) {
        l.innerHTML = '<div style="text-align:center;padding:20px;color:var(--text-muted);font-size:11px;">Sin egresos en esta sesión</div>';
        return;
    }
    l.innerHTML = egresos.map(e => `<div class="egr-item ${e.estado}">
        <div class="egr-item-top"><div class="egr-item-concepto">${e.concepto}</div><div class="egr-item-monto">- S/ ${e.monto.toFixed(2)}</div></div>
        <div class="egr-item-meta"><span>👤 ${e.responsable}</span><span>🕐 ${e.hora}</span><span>${tl[e.tipo] || e.tipo}</span>
        <span class="egr-badge ${e.estado}">${e.estado === 'pendiente' ? '⏳ Pendiente' : '✓ Liquidado'}</span></div>
        ${e.estado === 'liquidado'
            ? `<div class="egr-liq-detail"><div><span>Factura${e.numero_documento ? ' (' + e.numero_documento + ')' : ''}:</span><span class="mono">S/ ${(e.monto_factura ?? 0).toFixed(2)}</span></div>${e.monto_devuelto > 0 ? `<div><span>Vuelto a caja:</span><span class="mono" style="color:var(--green)">+ S/ ${e.monto_devuelto.toFixed(2)}</span></div>` : ''}</div>`
            : `<button class="btn-liquidar" onclick="abrirLiq(${e.id},${e.monto},'${e.concepto.replace(/'/g, "\\'")}','${e.responsable.replace(/'/g, "\\'")}')">📄 Liquidar (trajo factura)</button>`}
    </div>`).join('');
}

async function registrarEgreso() {
    const m = parseFloat(document.getElementById('eMonto').value),
        resp = document.getElementById('eResp').value.trim(),
        conc = document.getElementById('eConc').value.trim(),
        det = document.getElementById('eDet').value.trim(),
        tipo = document.getElementById('eTipo').value;
    if (!m || m <= 0) { toast('Ingresa monto', 'err'); return; }
    if (!resp) { toast('Ingresa responsable', 'err'); return; }
    if (!conc) { toast('Ingresa concepto', 'err'); return; }
    try {
        const r = await fetch(`${API}/egreso?centro_costo_id=1`, {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ monto: m, responsable: resp, concepto: conc, detalle: det || null, tipo })
        });
        const d = await r.json();
        if (d.success) {
            toast(d.mensaje, 'ok');
            ['eMonto', 'eResp', 'eConc', 'eDet'].forEach(x => document.getElementById(x).value = '');
            document.getElementById('eTipo').value = 'gasto';
            cargarEgresos();
        } else {
            const msg = (d.detail && typeof d.detail === 'object')
                ? (d.detail.mensaje || d.detail.message || JSON.stringify(d.detail))
                : (d.detail || d.mensaje || d.message || 'Error desconocido');
            toast(msg, 'err');
        }
    } catch (e) { toast(e.message || 'Error de conexión', 'err'); }
}


/* ══════════════════════════════════════════════════
   LIQUIDAR EGRESO
   ══════════════════════════════════════════════════ */
function abrirLiq(id, monto, concepto, responsable) {
    document.getElementById('liqId').value = id;
    document.getElementById('liqOriginal').value = monto;
    document.getElementById('liqInfo').innerHTML = `<strong>${concepto}</strong><br>Responsable: ${responsable}<br>Entregado: <strong>S/ ${monto.toFixed(2)}</strong>`;
    document.getElementById('liqFactura').value = '';
    document.getElementById('liqNroDoc').value = '';
    document.getElementById('liqVuelto').style.display = 'none';
    document.getElementById('modalLiquidar').classList.add('active');
    document.getElementById('liqFactura').focus();
}

function calcVuelto() {
    const o = parseFloat(document.getElementById('liqOriginal').value) || 0;
    const f = parseFloat(document.getElementById('liqFactura').value);
    const el = document.getElementById('liqVuelto');
    if (isNaN(f)) { el.style.display = 'none'; return; }
    const v = o - f;
    el.style.display = 'block';
    if (v > 0) { el.className = 'c-diff over'; el.textContent = `Vuelto a caja: + S/ ${v.toFixed(2)}`; }
    else if (v === 0) { el.className = 'c-diff ok'; el.textContent = '✓ Monto exacto'; }
    else { el.className = 'c-diff under'; el.textContent = '⚠ Factura mayor al entregado'; }
}

function cerrarModalLiq() { document.getElementById('modalLiquidar').classList.remove('active'); }

async function ejecutarLiq() {
    const id = document.getElementById('liqId').value;
    const mf = parseFloat(document.getElementById('liqFactura').value);
    const nd = document.getElementById('liqNroDoc').value.trim();
    if (isNaN(mf) || mf < 0) { toast('Ingresa monto factura', 'err'); return; }
    try {
        const r = await fetch(`${API}/egreso/${id}/liquidar`, {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ monto_factura: mf, numero_documento: nd || null })
        });
        const d = await r.json();
        if (d.success) { cerrarModalLiq(); toast(d.mensaje, 'ok'); cargarEgresos(); }
        else {
            const msg = (d.detail && typeof d.detail === 'object')
                ? (d.detail.mensaje || d.detail.message || JSON.stringify(d.detail))
                : (d.detail || d.mensaje || d.message || 'Error desconocido');
            toast(msg, 'err');
        }
    } catch (e) { toast(e.message || 'Error de conexión', 'err'); }
}


/* ══════════════════════════════════════════════════
   HISTORIAL
   ══════════════════════════════════════════════════ */
async function cargarHistorial() {
    const fecha = document.getElementById('histFecha').value;
    const tipo = document.getElementById('histTipo').value;
    if (!fecha) return;
    try {
        let url = `${API}/historial-cobros?fecha=${fecha}`;
        if (tipo) url += `&metodo_pago=${tipo}`;
        const r = await fetch(url);
        renderHistorial(await r.json());
    } catch (e) {
        document.getElementById('histLista').innerHTML = '<div class="hist-empty">Error cargando historial</div>';
    }
}

function renderHistorial(data) {
    const ops = data.operaciones || data.cobros || data || [];
    const lista = document.getElementById('histLista');
    const summ = document.getElementById('histSummary');

    if (ops.length) {
        const activos = ops.filter(o => o.status !== 'anulado' && o.status !== 'refunded');
        const anulados = ops.length - activos.length;
        const totalEfect = activos.filter(o => o.metodo_pago === 'efectivo').reduce((s, o) => s + (o.amount || o.total || 0), 0);
        const totalDigit = activos.filter(o => o.metodo_pago !== 'efectivo').reduce((s, o) => s + (o.amount || o.total || 0), 0);
        const totalGen = activos.reduce((s, o) => s + (o.amount || o.total || 0), 0);
        summ.innerHTML = `
            <span class="ss-item"><span class="ss-lbl">Ops</span><span class="ss-val">${activos.length}${anulados ? `<span style="color:var(--red)">(-${anulados})</span>` : ''}</span></span>
            <span class="ss-sep"></span>
            <span class="ss-item"><span class="ss-lbl">Total</span><span class="ss-val green">S/ ${totalGen.toFixed(2)}</span></span>
            <span class="ss-sep"></span>
            <span class="ss-item"><span class="ss-lbl">Efectivo</span><span class="ss-val">S/ ${totalEfect.toFixed(2)}</span></span>
            <span class="ss-sep"></span>
            <span class="ss-item"><span class="ss-lbl">Digital</span><span class="ss-val accent">S/ ${totalDigit.toFixed(2)}</span></span>`;
    } else { summ.innerHTML = ''; }

    if (!ops.length) { lista.innerHTML = '<div class="hist-empty">Sin operaciones en esta fecha</div>'; return; }

    lista.innerHTML = ops.map(o => {
        const hora = o.reviewed_at ? new Date(o.reviewed_at).toLocaleTimeString('es-PE', { hour: '2-digit', minute: '2-digit' }) : (o.hora || '--:--');
        const monto = o.amount || o.total || 0;
        const desc = o.descripcion_legible || o.descripcion || o.notes || 'Cobro';
        const compNum = o.numero_comprobante || o.comprobante_numero || '';
        const compCorto = compNum;
        const esAnulado = o.status === 'anulado' || o.status === 'refunded';
        const met = o.metodo_pago || o.payment_method || '';
        const ncParcialMatch = desc.match(/\[NC PARCIAL S\/([\d.]+)\]/);
        const ncNumMatch = desc.match(/\[NC:\s*([^\]]+)\]/);
        const ncMonto = ncParcialMatch ? ncParcialMatch[1] : null;
        const ncNumero = ncNumMatch ? ncNumMatch[1].trim() : null;
        const descBase = o.descripcion_legible || desc;
        const descLimpia = descBase.replace('[CAJA] ', '').replace(/\[NC PARCIAL S\/[\d.]+\][^\[]*/g, '').replace(/\[NC:[^\]]+\]/g, '').replace(/\[ANULADO\][^\[]*/g, '').replace(/\s*\[DEBT_IDS:[^\]]*\]/g, '').replace(/\s*\[CONCEPTOS_B64:[^\]]*\]/g, '').trim();

        let ncBadge = '';
        if (ncParcialMatch && !esAnulado) {
            ncBadge = `<span class="hi-nc-badge">NC -${ncMonto}</span>`;
        }
        if (ncNumero) {
            ncBadge += `<span class="hi-nc-num">${ncNumero}</span>`;
        }

        return `<div class="hi-card${esAnulado ? ' hi-anulado' : ''}">
            <div class="hi-row1">
                <span class="hi-desc">${descLimpia}${ncBadge}</span>
                <span class="hi-monto">${esAnulado ? '<s>' : ''}S/ ${monto.toFixed(2)}${esAnulado ? '</s>' : ''}</span>
            </div>
            <div class="hi-row2">
                <span class="hi-hora">${hora}</span>
                ${compCorto ? `<span class="hi-comp">${compCorto}</span>` : ''}
                <span class="hi-met">${met}</span>
                ${esAnulado ? '<span class="hi-badge-anul">anulado</span>' : ''}
                ${!esAnulado && o.anulacion_pendiente ? '<span class="hi-badge-anul" style="background:rgba(249,198,74,.15);color:#f9c64a" title="Pendiente de decisión del Administrador">Anulación solicitada</span>' : ''}
                <span class="hi-actions">
                    ${compNum && !esAnulado ? `<button class="hi-btn-pdf" onclick="verComprobante(${o.id})" title="Ver PDF">📄</button>` : ''}
                    ${compNum && !esAnulado ? `<button class="hi-btn-pdf" onclick="reenviarComprobanteHistorial(${o.id}, '${String(compNum).replace(/'/g, '')}', ${monto})" title="Reenviar comprobante (enlace público)">📤</button>` : ''}
                    ${!esAnulado ? (o.anulacion_pendiente
                        ? `<button class="hi-btn-anul" disabled style="opacity:.45;cursor:not-allowed" title="Hay una solicitud de anulación pendiente">✕</button>`
                        : `<button class="hi-btn-anul" onclick="mostrarAnular(${o.id},'${descLimpia.replace(/'/g, "\\'")}',${monto})">✕</button>`) : ''}
                </span>
            </div>
        </div>`;
    }).join('');
}

function exportarDia() {
    const fecha = document.getElementById('histFecha').value;
    if (!fecha) { toast('Selecciona una fecha', 'err'); return; }
    window.open(`/api/reportes/exportar-dia?fecha=${fecha}`, '_blank');
}

async function verSesionesAnteriores() {
    try {
        const r = await fetch('/api/caja/sesiones-caja?estado=cerrada&limit=10');
        const d = await r.json();
        const sesiones = d.sesiones || [];
        if (!sesiones.length) { toast('No hay sesiones cerradas', 'info'); return; }
        const items = sesiones.map(s => {
            const dif = s.diferencia || 0;
            const difStr = Math.abs(dif) < 0.01 ? '✓' : `${dif >= 0 ? '+' : ''}${dif.toFixed(2)}`;
            return `${s.fecha} — ${s.cajero} — S/ ${s.total_cobros.toFixed(2)} — ${difStr}`;
        });
        const listaItems = sesiones.map((s, i) => ({
            label: items[i],
            value: s.id,
        }));
        cajaModal.lista('Sesiones cerradas — selecciona para PDF', listaItems, (val) => {
            if (val) window.open(`/api/caja/cierre-caja/${val}/pdf`, '_blank');
        });
    } catch (e) { toast('Error cargando sesiones', 'err'); }
}


/* ══════════════════════════════════════════════════
   ANULACIÓN
   ══════════════════════════════════════════════════ */
function mostrarAnular(payId, desc, monto) {
    document.getElementById('anularPayId').value = payId;
    document.getElementById('anularTotal').value = monto;
    document.getElementById('anularInfo').innerHTML = `<strong>S/ ${monto.toFixed(2)}</strong> — ${desc.replace('[CAJA] ', '')}`;
    document.getElementById('anularMotivo').value = '01';
    document.getElementById('anularObs').value = '';
    document.getElementById('anularMonto').value = '';
    document.getElementById('anularMontoCont').style.display = 'none';
    const _mi = document.getElementById('anularMotivoInterno'); if (_mi) _mi.value = '';
    document.getElementById('modalAnular').classList.add('active');
    // Flujo de dos pasos según el toggle (la barrera REAL es el 403 del backend).
    const _btnEmitir = document.getElementById('btnEmitirAnul');
    const _btnSolic = document.getElementById('btnSolicitarAnul');
    const _warn = document.getElementById('anularWarn');
    if (window.CAJA_PUEDE_NC === false) {
        // Cajera sin permiso: SOLO puede solicitar; el Administrador emite.
        if (_btnEmitir) _btnEmitir.style.display = 'none';
        if (_btnSolic) _btnSolic.style.display = '';
        if (_warn) _warn.innerHTML = 'ℹ No emites NC. Enviarás una <b>solicitud de anulación</b> al Administrador con tu sustento.';
    } else {
        // admin/sote o cajera con toggle en True: puede solicitar o emitir directo.
        if (_btnEmitir) _btnEmitir.style.display = '';
        if (_btnSolic) _btnSolic.style.display = '';
        if (_warn) _warn.innerHTML = '⚠ "Emitir directo" emite la NC ante SUNAT y revierte las deudas. "Solicitar" la deja pendiente de aprobación.';
    }
}

async function solicitarAnulacion() {
    const payId = document.getElementById('anularPayId').value;
    let motivo = document.getElementById('anularMotivo').value;
    const motivoInterno = document.getElementById('anularMotivoInterno').value.trim();
    const totalOriginal = parseFloat(document.getElementById('anularTotal').value) || 0;
    const motivosParciales = ['04', '05', '07'];
    let montoAnular = totalOriginal;
    if (motivosParciales.includes(motivo)) {
        montoAnular = parseFloat(document.getElementById('anularMonto').value) || 0;
        if (montoAnular <= 0) { toast('Ingresa el monto', 'err'); return; }
        if (montoAnular > totalOriginal) { toast(`El monto no puede superar S/ ${totalOriginal.toFixed(2)}`, 'err'); return; }
    }
    if (!motivoInterno) { toast('Escribe el argumento para el Administrador', 'err'); return; }
    try {
        const r = await fetch(`${API}/solicitar-anulacion`, {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                payment_id: parseInt(payId), motivo_codigo: motivo, motivo_interno: motivoInterno,
                monto: motivosParciales.includes(motivo) ? montoAnular : null
            })
        });
        const d = await r.json().catch(() => ({}));
        if (d.success) {
            cerrarModalAnular(); toast(d.mensaje || 'Solicitud enviada al Administrador', 'ok');
            if (typeof cargarHistorial === 'function') cargarHistorial();
            // Tanda 13: la lista de comprobantes muestra «Anulación solicitada» y deshabilita «Anular».
            if (typeof buscarComprobantes === 'function' && document.getElementById('compLista')) buscarComprobantes(compPageActual || 1);
        }
        else { toast(d.detail || 'No se pudo enviar la solicitud', 'err'); }
    } catch (e) { toast('Error de red', 'err'); }
}

function cerrarModalAnular() { document.getElementById('modalAnular').classList.remove('active'); }

function toggleMontoParcial() {
    const m = document.getElementById('anularMotivo').value;
    const necesitaMonto = ['04', '05', '07'].includes(m);
    document.getElementById('anularMontoCont').style.display = necesitaMonto ? 'block' : 'none';
    if (necesitaMonto) document.getElementById('anularMonto').focus();
}

async function ejecutarAnulacion() {
    const payId = document.getElementById('anularPayId').value;
    let motivo = document.getElementById('anularMotivo').value;
    const obs = document.getElementById('anularObs').value.trim();
    let motivoTexto = document.getElementById('anularMotivo').selectedOptions[0].text;
    const totalOriginal = parseFloat(document.getElementById('anularTotal').value) || 0;
    let montoAnular = totalOriginal;
    const motivosParciales = ['04', '05', '07'];
    if (motivosParciales.includes(motivo)) {
        montoAnular = parseFloat(document.getElementById('anularMonto').value) || 0;
        if (montoAnular <= 0) { toast('Ingresa el monto', 'err'); return; }
        if (montoAnular > totalOriginal) { toast(`El monto no puede superar S/ ${totalOriginal.toFixed(2)}`, 'err'); return; }
        if (motivo === '07' && Math.abs(montoAnular - totalOriginal) < 0.01) { motivo = '06'; motivoTexto = 'Devolución total'; }
    }
    const esParcial = motivosParciales.includes(motivo);
    cajaModal.confirmar(
        `¿Confirmas la ${esParcial ? 'operación por S/ ' + montoAnular.toFixed(2) : 'ANULACIÓN'}?\nMotivo: ${motivoTexto}`,
        esParcial ? 'Confirmar' : 'ANULAR',
        async (ok) => {
            if (!ok) return;
            try {
                const r = await fetch(`${API}/anular-cobro`, {
                    method: 'POST', headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ payment_id: parseInt(payId), motivo_codigo: motivo, motivo_texto: motivoTexto, monto: montoAnular, observaciones: obs })
                });
                const d = await r.json().catch(() => ({}));
                if (d.success) {
                    cerrarModalAnular();
                    const restauradas = (d.deudas_restauradas || []).length;
                    const omitidas = (d.deudas_omitidas || []).length;
                    let msg = 'Cobro anulado';
                    if (d.nota_credito) msg += ` · NC: ${d.nota_credito} (en proceso SUNAT)`;
                    if (restauradas > 0) msg += ` · ${restauradas} deuda(s) restaurada(s)`;
                    if (omitidas > 0) msg += ` · ${omitidas} omitida(s)`;
                    toast(msg, 'ok');
                    cargarHistorial(); cargarResumen();
                } else {
                    let msg = 'Error al anular';
                    const det = d.detail;
                    if (typeof det === 'string') msg = det;
                    else if (det && typeof det === 'object') msg = det.mensaje || det.message || det.error || msg;
                    else if (typeof d.error === 'string') msg = d.error;
                    else if (typeof d.mensaje === 'string') msg = d.mensaje;
                    toast(msg, 'err');
                }
            } catch (e) { toast(e.message || 'Error de conexión', 'err'); }
        },
        true
    );
}


/* ══════════════════════════════════════════════════
   COMPROBANTES
   ══════════════════════════════════════════════════ */
let compPageActual = 1;

async function buscarComprobantes(page = 1) {
    compPageActual = page;
    const buscar = document.getElementById('compBuscar').value.trim();
    const tipo = document.getElementById('compTipo').value;
    const estado = document.getElementById('compEstado').value;
    let url = `${API}/comprobantes?page=${page}&limit=20`;
    if (buscar) url += `&buscar=${encodeURIComponent(buscar)}`;
    if (tipo) url += `&tipo=${tipo}`;
    if (estado) url += `&estado=${estado}`;
    try {
        const r = await fetch(url);
        renderComprobantes(await r.json());
    } catch (e) {
        document.getElementById('compLista').innerHTML = '<div class="hist-empty">Error cargando comprobantes</div>';
    }
}

function renderComprobantes(data) {
    const lista = document.getElementById('compLista');
    const pag = document.getElementById('compPaginacion');
    const summ = document.getElementById('compSummary');
    const comps = data.comprobantes || [];

    summ.innerHTML = data.total > 0
        ? `<span class="ss-item"><span class="ss-val">${data.total}</span> <span class="ss-lbl">comprobante(s)</span></span> <span class="ss-sep"></span> <span class="ss-item"><span class="ss-lbl">Pág.</span> <span class="ss-val">${data.page}/${data.pages}</span></span>`
        : '';

    if (!comps.length) {
        lista.innerHTML = '<div class="hist-empty">No se encontraron comprobantes</div>';
        pag.innerHTML = ''; return;
    }

    const tipoNames = { '01': 'Factura', '03': 'Boleta', '07': 'NC', '08': 'ND' };

    lista.innerHTML = comps.map(c => {
        const esNC = c.tipo === '07' || c.tipo === '08';
        const tipoLabel = tipoNames[c.tipo] || c.tipo;
        const numCorto = c.numero_formato || '';
        // Fecha completa: "17/02/2026 10:03"
        const fechaCorta = (c.fecha || '').replace(/:\d{2}$/, ''); // solo quitar segundos si los hay

        const msgSunat = c.sunat_response_description
            ? `<span class="sunat-msg-icon" onclick="mostrarMsgSunat(${c.id})" title="Ver mensaje SUNAT">ℹ️</span>`
            : '';
        const puedeReenviar = c.status === 'pending' || c.status === 'rejected';
        const btnReenviar = puedeReenviar
            ? `<button class="co-btn-reenviar" onclick="reenviarComprobante(${c.id}, this)" title="Reenviar a SUNAT">↺ Reenviar</button>`
            : '';

        return `<div class="co-card${esNC ? ' co-nc' : ''}" data-comp-id="${c.id}">
            <div class="co-row1">
                <span class="co-num">${numCorto}${esNC ? `<span class="co-tipo-nc">${tipoLabel}</span>` : ''}</span>
                <span class="co-monto${esNC ? ' co-monto-nc' : ''}">${c.total.toFixed(2)}</span>
            </div>
            <div class="co-row2">
                <span class="co-cliente">${c.cliente_nombre || 'Sin cliente'}${c.cliente_doc ? ` · ${c.cliente_doc}` : ''}</span>
                ${statusBadge(c.status, c.estado_label)} ${msgSunat}
            </div>
            <div class="co-row3">
                <span class="co-fecha">${fechaCorta}</span>
                <span class="co-actions">
                    ${c.pdf_url ? `<button class="co-btn-pdf" onclick="window.open('/api/caja/comprobantes/${c.id}/pdf','_blank')" title="Ver PDF">📄 PDF</button>` : ''}
                    ${btnReenviar}
                    ${c.status === 'accepted' && !esNC ? (c.anulacion_pendiente
                        ? `<span class="st-badge st-warn" title="Pendiente de decisión del Administrador">Anulación solicitada</span>
                           <button class="co-btn-anul" disabled style="opacity:.45;cursor:not-allowed" title="Hay una solicitud de anulación pendiente">Anular</button>`
                        : `<button class="co-btn-anul" onclick="mostrarAnular(${c.payment_id},'${(c.cliente_nombre || '').replace(/'/g, "\\'")} - ${numCorto}',${c.total})">Anular</button>`) : ''}
                </span>
            </div>
        </div>`;
    }).join('');

    if (data.pages > 1) {
        let pagHTML = '';
        if (data.page > 1) pagHTML += `<button class="pag-btn" onclick="buscarComprobantes(${data.page - 1})">‹</button>`;
        for (let i = Math.max(1, data.page - 2); i <= Math.min(data.pages, data.page + 2); i++) {
            pagHTML += `<button class="pag-btn${i === data.page ? ' pag-active' : ''}" onclick="buscarComprobantes(${i})">${i}</button>`;
        }
        if (data.page < data.pages) pagHTML += `<button class="pag-btn" onclick="buscarComprobantes(${data.page + 1})">›</button>`;
        pag.innerHTML = pagHTML;
    } else { pag.innerHTML = ''; }
}

async function reenviarComprobante(comprobanteId, btnEl) {
    const original = btnEl.innerHTML;
    btnEl.disabled = true;
    btnEl.textContent = '...';
    try {
        const r = await fetch(`${API}/comprobantes/${comprobanteId}/reenviar`, { method: 'POST' });
        const data = await r.json().catch(() => ({}));
        if (r.ok && data.ok) {
            toast('Comprobante reenviado y aceptado', 'ok');
            setTimeout(() => buscarComprobantes(compPageActual), 800);
        } else {
            const msg = (data && (data.detail || data.mensaje)) || 'Error al reenviar';
            toast(msg, 'err');
            btnEl.disabled = false;
            btnEl.innerHTML = original;
            setTimeout(() => buscarComprobantes(compPageActual), 800);
        }
    } catch (e) {
        toast('Error de conexión', 'err');
        btnEl.disabled = false;
        btnEl.innerHTML = original;
    }
}

async function mostrarMsgSunat(comprobanteId) {
    let mensaje = '';
    try {
        const r = await fetch(`${API}/comprobantes/${comprobanteId}/estado`);
        if (r.ok) {
            const d = await r.json();
            mensaje = d.sunat_response_description || 'Sin mensaje SUNAT';
        } else {
            mensaje = 'No se pudo obtener el mensaje';
        }
    } catch (e) {
        mensaje = 'Error de conexión';
    }
    const existing = document.getElementById('modal-sunat-msg');
    if (existing) existing.remove();
    const div = document.createElement('div');
    div.id = 'modal-sunat-msg';
    div.className = 'sunat-msg-modal';
    const safe = String(mensaje).replace(/</g, '&lt;').replace(/>/g, '&gt;');
    div.innerHTML = `
        <div class="sunat-msg-box">
            <strong>Respuesta SUNAT</strong>
            <p class="sunat-msg-body">${safe}</p>
            <button class="sunat-msg-close" onclick="document.getElementById('modal-sunat-msg').remove()">Cerrar</button>
        </div>`;
    document.body.appendChild(div);
}


/* ══════════════════════════════════════════════════
   MENÚ / LOGOUT
   ══════════════════════════════════════════════════ */
function toggleMenu() {
    const m = document.getElementById('headerMenu');
    m.classList.toggle('active');
    if (m.classList.contains('active')) {
        setTimeout(() => document.addEventListener('click', cerrarMenuFuera, { once: true }), 10);
    }
}

function cerrarMenuFuera(e) {
    const m = document.getElementById('headerMenu');
    if (!e.target.closest('.hdr-menu')) m.classList.remove('active');
}

function notificarDesdeCaja() {
    document.getElementById('headerMenu').classList.remove('active');
    toast('Notificaciones: próximamente', 'ok');
}

function cerrarSesionUsuario() {
    document.getElementById('headerMenu').classList.remove('active');
    window.location.href = '/auth/logout';   // tanda 42: la ruta real es GET /auth/logout (/logout no existe)
}


/* ══════════════════════════════════════════════════
   TOAST
   ══════════════════════════════════════════════════ */
function toast(msg, type = 'ok') {
    const el = document.createElement('div');
    el.className = `toast toast-${type}`;
    el.textContent = msg;
    document.getElementById('toastBox').appendChild(el);
    setTimeout(() => el.remove(), 3000);
}


/* ══════════════════════════════════════════════════
   VERIFICACIÓN DE PAGO BANCARIO
   (VerificadorPago — protegido con try-catch)
   ══════════════════════════════════════════════════ */
let verifCaja = null;

try {
    if (typeof VerificadorPago !== 'undefined') {
        verifCaja = new VerificadorPago({
            intervalo: 10000,
            maxIntentos: 12,
            onVerificado: (data) => {
                const badge = document.getElementById('verifBadge');
                badge.className = 'verif-ok';
                document.getElementById('verifIcon').textContent = '✅';
                document.getElementById('verifText').innerHTML =
                    `<strong>Pago verificado</strong> — ${data.banco.toUpperCase()} ${data.codigo_operacion ? '#' + data.codigo_operacion : ''}`;
                document.getElementById('verifTimer').textContent = data.fecha || '';
                if (typeof toast === 'function') toast(data.message, 'ok');
                setTimeout(() => { badge.style.display = 'none'; }, 10000);
            },
            onTimeout: (monto, metodo, paymentId) => {
                const badge = document.getElementById('verifBadge');
                badge.className = 'verif-fail';
                document.getElementById('verifIcon').textContent = '⚠️';
                document.getElementById('verifText').innerHTML =
                    `No verificado aún — <a href="#" onclick="reiniciarVerifCaja(${monto},'${metodo}',${paymentId});return false;" style="color:var(--accent);">Reintentar</a>`;
                document.getElementById('verifTimer').textContent = '';
            },
            onProgreso: (intento, max) => {
                const segs = (max - intento) * 10;
                document.getElementById('verifTimer').textContent = `${segs}s`;
                document.getElementById('verifIcon').textContent = '🔍';
                document.getElementById('verifIcon').className = 'verif-pulsing';
            },
        });
    }
} catch (e) {
    console.warn('[Caja] VerificadorPago no disponible:', e.message);
}

function verificarPagoDigital(monto, metodo, paymentId) {
    if (!verifCaja) return;
    const badge = document.getElementById('verifBadge');
    badge.style.display = 'flex';
    badge.className = '';
    document.getElementById('verifIcon').textContent = '🔍';
    document.getElementById('verifIcon').className = 'verif-pulsing';
    document.getElementById('verifText').textContent = `Verificando pago S/ ${monto.toFixed(2)} (${metodo})...`;
    document.getElementById('verifTimer').textContent = '120s';
    verifCaja.iniciar(monto, metodo, paymentId);
}

function reiniciarVerifCaja(monto, metodo, paymentId) {
    verificarPagoDigital(monto, metodo, paymentId);
}



/* =====================================================
    FUNCIONES PARA QUE CAJE VEA DEUDAS DE INHÁBILES
    Y PROPONGA FRACCIONAMIENTOS EN LOS PAGOS
 ========================================================*/
 /* ══════════════════════════════════════════════════
   SITUACIÓN COLEGIADO INHÁBIL
   ══════════════════════════════════════════════════ */

let _situacion = null;   // cache del último fetch

async function cargarSituacion(col) {
    // Solo para inhábiles
    if (col.habilitado) { limpiarSituacion(); return; }

    try {
        const r = await fetch(`/api/finanzas/situacion/${col.id}`);
        if (!r.ok) return;
        _situacion = await r.json();
        renderSituacion(_situacion);
    } catch (e) {
        console.warn('[CAJA] Error cargando situación:', e);
    }
}

function limpiarSituacion() {
    _situacion = null;
    const el = document.getElementById('panel-situacion');
    if (el) el.remove();
}

function renderSituacion(data) {
    // Quitar panel anterior si existe
    limpiarSituacion();

    const { deudas, total, califica_fraccionamiento, plan_activo } = data;
    const campana = null;   // tanda 45: el aviso fijo de finanzas.py se retira; el pronto pago va en el panel de deudas

    // Agrupar por año
    const grupos = {};
    deudas.forEach(d => {
        const m = (d.periodo || '').match(/(\d{4})/);
        const anio = m ? m[1] : 'Sin año';
        if (!grupos[anio]) grupos[anio] = { items: [], subtotal: 0 };
        grupos[anio].items.push(d);
        grupos[anio].subtotal += d.balance;
    });
    const anios = Object.keys(grupos).sort((a, b) => parseInt(b) - parseInt(a));

    // Banner campaña
    const campBanner = campana ? `
        <div style="background:rgba(245,158,11,.08);border:1px solid rgba(245,158,11,.2);
                    border-radius:10px;padding:10px 14px;margin-bottom:12px;
                    display:flex;align-items:center;gap:10px">
            <span style="font-size:22px">🎯</span>
            <div>
                <div style="font-size:12px;font-weight:700;color:#f59e0b">${campana.nombre} — ${Math.round(campana.descuento_pct*100)}% dto.</div>
                <div style="font-size:11px;color:#94a3b8">${campana.descripcion} · Hasta ${campana.fecha_fin}</div>
            </div>
        </div>` : '';

    // Deuda por año
    const deudaHTML = anios.map((anio, idx) => `
        <div style="margin-bottom:6px;border:1px solid rgba(239,68,68,.15);border-radius:10px;overflow:hidden">
            <div onclick="toggleSitAnio('sit-${anio}')"
                 style="display:flex;align-items:center;justify-content:space-between;
                        padding:10px 14px;cursor:pointer;background:rgba(239,68,68,.04)">
                <div style="display:flex;align-items:center;gap:8px">
                    <span style="font-size:13px;font-weight:700">${anio}</span>
                    <span style="font-size:10px;color:#94a3b8;background:rgba(255,255,255,.06);
                                 padding:2px 8px;border-radius:20px">
                        ${grupos[anio].items.length} concepto${grupos[anio].items.length > 1 ? 's' : ''}
                    </span>
                </div>
                <span style="font-size:13px;font-weight:700;color:${grupos[anio].subtotal > 100 ? '#f87171' : '#e2e8f0'}">
                    S/ ${grupos[anio].subtotal.toFixed(2)}
                </span>
            </div>
            <div id="sit-${anio}" style="display:${idx === 0 ? 'block' : 'none'}">
                ${grupos[anio].items.map(d => `
                    <div style="display:flex;justify-content:space-between;align-items:center;
                                padding:8px 14px;border-top:1px solid rgba(255,255,255,.04);
                                font-size:12px">
                        <div>
                            <div style="font-weight:600;color:#e2e8f0">${d.concept}</div>
                            <div style="color:#64748b">${d.period_label || d.periodo || ''}</div>
                        </div>
                        <div style="font-weight:700;color:#fca5a5">S/ ${d.balance.toFixed(2)}</div>
                    </div>`).join('')}
            </div>
        </div>`).join('');

    // Simulador de fraccionamiento (visible solo si califica)
    const simHTML = califica_fraccionamiento ? `
        <div style="background:rgba(99,102,241,.06);border:1px solid rgba(99,102,241,.15);
                    border-radius:10px;padding:14px;margin-top:14px">
            <div style="font-size:12px;font-weight:700;color:#818cf8;margin-bottom:10px">
                🧮 Simulador de Fraccionamiento
            </div>
            <div style="font-size:11px;color:#94a3b8;margin-bottom:10px;line-height:1.5">
                Deuda total: <strong style="color:#e2e8f0">S/ ${total.toFixed(2)}</strong> ·
                Inicial sugerida (20%): <strong style="color:#e2e8f0">S/ ${(total * 0.20).toFixed(2)}</strong> <span style="color:#64748b">· monto libre</span>
            </div>
            <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-bottom:10px">
                <div>
                    <label style="font-size:10px;color:#64748b;display:block;margin-bottom:4px">
                        Cuota inicial (S/)
                    </label>
                    <input type="number" id="sit-fracc-ini" 
                           min="0" step="10"
                           value="${(total * 0.20).toFixed(2)}"
                           oninput="calcSitFracc(${total})"
                           style="width:100%;padding:8px 10px;background:rgba(15,23,42,.6);
                                  border:1px solid rgba(99,102,241,.3);border-radius:8px;
                                  color:#fff;font-size:13px;font-weight:700">
                </div>
                <div>
                    <label style="font-size:10px;color:#64748b;display:block;margin-bottom:4px">
                        N° cuotas (máx. <span id="sit-fracc-maxlbl">${_fraccMaxCuotas()}</span>)
                    </label>
                    <select id="sit-fracc-n" onchange="calcSitFracc(${total})"
                            style="width:100%;padding:8px 10px;background:rgba(15,23,42,.6);
                                   border:1px solid rgba(99,102,241,.3);border-radius:8px;
                                   color:#fff;font-size:13px">
                        ${_fraccNumOpts('cuotas')}
                    </select>
                </div>
            </div>
            <div id="sit-fracc-result" style="font-size:11px;color:#94a3b8;text-align:center"></div>
        </div>` : (plan_activo ? `
        <div id="sit-fracc-detalle" style="margin-top:14px"></div>` : (total > 0 ? `
        <div id="sit-fracc-min"></div>` : ''));   // tanda 14: en vez de ocultar el simulador sin aviso

    // Botón constancia
    const constanciaBtn = `
        <button onclick="agregarConstanciaCaja()"
                style="width:100%;margin-top:14px;padding:10px;border:none;border-radius:10px;
                       font-size:12px;font-weight:700;cursor:pointer;
                       background:linear-gradient(135deg,#059669,#10b981);color:#fff;
                       display:flex;align-items:center;justify-content:center;gap:8px">
            📜 Agregar Constancia de Habilidad al cobro
            <span style="background:rgba(255,255,255,.2);padding:2px 8px;border-radius:20px">S/ 10</span>
        </button>`;

    // Beneficios rápidos
    const beneficios = `
        <div style="margin-top:14px;border-top:1px solid rgba(255,255,255,.06);padding-top:12px">
            <div style="font-size:10px;font-weight:700;color:#64748b;text-transform:uppercase;
                        letter-spacing:1px;margin-bottom:8px">Al regularizarse recupera</div>
            <div style="display:grid;gap:6px">
                ${['🎓 Capacitaciones gratuitas del colegio',
                   '💼 Acceso a bolsa laboral exclusiva',
                   '📜 Constancia de Habilidad inmediata (S/ 10)',
                   '🔔 Alertas tributarias en su celular',
                   '🤝 Respaldo legal del colegio'].map(b => `
                    <div style="font-size:11px;color:#94a3b8;display:flex;align-items:center;gap:6px">
                        ${b}
                    </div>`).join('')}
            </div>
        </div>`;

    // Panel completo
    const panel = document.createElement('div');
    panel.id = 'panel-situacion';
    panel.innerHTML = `
        <div style="background:rgba(239,68,68,.04);border:1px solid rgba(239,68,68,.15);
                    border-radius:12px;padding:14px;margin-bottom:12px">
            <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:12px">
                <div style="font-size:12px;font-weight:700;color:#f87171;text-transform:uppercase;
                            letter-spacing:.5px">⚠ Colegiado Inhábil</div>
                <div style="font-size:16px;font-weight:800;color:#f87171">S/ ${total.toFixed(2)}</div>
            </div>

            ${campBanner}

            <div style="font-size:10px;font-weight:700;color:#64748b;text-transform:uppercase;
                        letter-spacing:1px;margin-bottom:8px">Deuda por año</div>
            ${deudaHTML}
            ${simHTML}
            ${constanciaBtn}
            ${beneficios}
        </div>`;

    // Insertar ANTES del panel de deudas existente
    const panelDeudas = document.getElementById('panelDeudas');
    panelDeudas.insertBefore(panel, panelDeudas.firstChild);

    // Calcular resultado inicial del simulador
    if (califica_fraccionamiento) calcSitFracc(total);
    else if (!plan_activo && total > 0 && typeof CondicionesFracc !== 'undefined')
        CondicionesFracc.pintarMinimo('sit-fracc-min', total);   // tanda 14

    // Cargar detalle del plan de fraccionamiento (si hay uno activo)
    if (plan_activo && data.colegiado?.id) {
        _loadFraccDetalle(data.colegiado.id, '#sit-fracc-detalle');
    }
}

function toggleSitAnio(id) {
    const el = document.getElementById(id);
    if (el) el.style.display = el.style.display === 'none' ? 'block' : 'none';
}

function calcSitFracc(total) {
    const ini = parseFloat(document.getElementById('sit-fracc-ini')?.value || 0);
    const n   = parseInt(document.getElementById('sit-fracc-n')?.value || 3);
    const res = document.getElementById('sit-fracc-result');
    if (!res) return;

    _ensureFraccParams();
    const _P = _fraccParams || {};
    const CUOTA_MIN = (_P.cuota_minima != null) ? Number(_P.cuota_minima) : 100;
    const minIni = Math.ceil(total * 0.20);   // SUGERENCIA (fórmula congelada: ceil del 20%)
    const saldo = total - ini;
    const _rep = _repartoEntero(saldo, n);
    const cuota = _rep.regular;
    if (cuota < CUOTA_MIN) {
        res.innerHTML = `<span style="color:#f87171">⚠ ${_txtAvisoCuotaMin(saldo, CUOTA_MIN, _maxCuotasParam())}</span>`;
        return;
    }
    // Inicial de monto LIBRE: si está bajo el sugerido, advertencia suave pero el plan SE MUESTRA igual.
    const _warnIni = (ini < minIni)
        ? `<div style="color:#f59e0b;font-size:11px;text-align:center;margin-bottom:4px">⚠ Inicial bajo el sugerido (S/ ${minIni.toFixed(2)}) — se registra igual.</div>`
        : '';
    res.innerHTML = _warnIni + `
        <div style="background:rgba(99,102,241,.08);border-radius:8px;padding:10px;text-align:left;margin-top:6px">
            <div style="display:grid;grid-template-columns:1fr 1fr 1fr;gap:6px;text-align:center">
                <div>
                    <div style="font-size:10px;color:#64748b">Inicial</div>
                    <div style="font-size:14px;font-weight:800;color:#818cf8">S/ ${ini.toFixed(2)}</div>
                </div>
                <div>
                    <div style="font-size:10px;color:#64748b">Cuotas</div>
                    <div style="font-size:14px;font-weight:800;color:#818cf8">${n}</div>
                </div>
                <div>
                    <div style="font-size:10px;color:#64748b">Total</div>
                    <div style="font-size:14px;font-weight:800;color:#e2e8f0">S/ ${total.toFixed(2)}</div>
                </div>
            </div>
            ${_bloquePlanTxt(ini, _rep)}
            <div style="margin-top:8px;font-size:11px;color:#4ade80;text-align:center">
                ✓ Al pagar la inicial → hábil inmediatamente
            </div>
        </div>`;
}

async function agregarConstanciaCaja() {
    // Buscar concepto "Constancia de Habilidad" en el catálogo ya cargado
    const conc = conceptosDisp.find(c =>
        c.nombre?.toLowerCase().includes('constancia') ||
        c.nombre?.toLowerCase().includes('habilidad')
    );
    if (conc) {
        agregarConcepto(conc);   // función existente de caja.js
        toast('Constancia de Habilidad agregada al cobro — S/ 10', 'ok');
    } else {
        // Fallback: agregar como ítem libre
        carrito.push({
            tipo:        'concepto',
            concepto_id: null,
            descripcion: 'Constancia de Habilidad Profesional',
            monto:       10.00,
        });
        renderCarrito();
        toast('Constancia S/ 10 agregada al cobro', 'ok');
    }
}


/* =====================================================
    INICIALIZACIÓN de
 ========================================================*/
let _modalSit = null;   // datos de situación cargados

/* ── ABRIR MODAL ─────────────────────────────────────────────────── */

/* ══════════════════════════════════════════════════
   TANDA 27 — ACUERDO 007 EN LA FICHA (al pagar la cuota inicial; desacoplado del cobro)
   Estado: qué se condona, si ya se aplicó, último fallo. Botón «Aplicar Acuerdo 007»: admin, tesorero, sote.
   ══════════════════════════════════════════════════ */
function _t27PuedeAplicar() { return ['admin', 'tesorero', 'sote'].includes(String(window.CAJA_ROL || '')); }
async function _t27Montar(colId) {
    const host = document.getElementById('modal-inhabil-inner');
    if (!host || !colId) return;
    let box = document.getElementById('t27-acuerdo');
    if (!box) { box = document.createElement('div'); box.id = 't27-acuerdo'; host.appendChild(box); }
    box.style.cssText = 'margin:10px 16px 16px;padding:10px 12px;border-radius:10px;font-size:12px;' +
        'border:1px solid rgba(34,197,94,.3);background:rgba(34,197,94,.06);color:#cbd5e1';
    box.innerHTML = 'Acuerdo 007: consultando…';
    let d;
    try {
        const r = await fetch(`/api/secretaria/acuerdo-007/estado/${colId}`);
        d = await r.json();
        if (!r.ok) throw new Error((d && d.detail) || r.status);
    } catch (e) {
        box.style.borderColor = 'rgba(239,68,68,.5)'; box.style.background = 'rgba(239,68,68,.08)';
        box.innerHTML = `<strong style="color:#fca5a5">Acuerdo 007: no se pudo evaluar.</strong> ${_esc(String(e.message || e))}`;
        return;
    }
    const p = d.plan;
    const lista = (d.condonables || []).map(c => `<div>• ${_esc(c.concepto || '')} ${_esc(c.periodo || '')} — ${_soles(c.monto)}</div>`).join('');
    let estado = '';
    if (!d.vigente) estado = 'El Acuerdo no está vigente hoy.';
    else if (p && p.aplicado) estado = `<span style="color:#4ade80">✓ Aplicado: ${p.aplicado.deudas} deuda(s), ${_soles(p.aplicado.monto)}</span>`;
    else if (!d.condonables || !d.condonables.length) estado = 'No hay deudas condonables.';
    else if (!p) estado = `Se condonarán ${_soles(d.total)} cuando fraccione y pague la cuota inicial.`;
    else if (!p.inicial_pagada) estado = `Se condonarán ${_soles(d.total)} al pagar la cuota inicial del plan ${_esc(p.codigo || '')}.`;
    else estado = `<span style="color:#f9c64a">Pendiente: inicial pagada; falta aplicar (${_soles(d.total)}).</span>`;
    const fallo = (p && p.ultimo_fallo && !p.aplicado) ? `<div style="color:#fca5a5;margin-top:4px">⚠ Último intento falló: ${_esc(p.ultimo_fallo.motivo)}</div>` : '';
    const boton = (d.puede_aplicar && _t27PuedeAplicar() && p)
        ? `<button type="button" id="t27-aplicar" style="margin-top:8px;padding:6px 12px;border:0;border-radius:8px;background:#16a34a;color:#fff;cursor:pointer">Aplicar Acuerdo 007</button>` : '';
    box.innerHTML = `<div style="font-weight:700;color:#4ade80;margin-bottom:2px">Acuerdo 007 · ${_esc(d.sustento || '')}</div>
        <div>${estado}</div>${lista && !(p && p.aplicado) ? `<div style="margin-top:4px;color:#94a3b8">${lista}</div>` : ''}${fallo}${boton}
        <div id="t27-msg" style="margin-top:4px"></div>`;
    const b = document.getElementById('t27-aplicar');
    if (b) b.onclick = async () => {
        b.disabled = true; b.textContent = 'Aplicando…';
        const m = document.getElementById('t27-msg');
        try {
            const r = await fetch(`/api/secretaria/acuerdo-007/aplicar/${p.id}`, { method: 'POST' });
            const x = await r.json().catch(() => ({}));
            if (!r.ok) throw new Error(x.detail || ('error ' + r.status));
            m.innerHTML = `<span style="color:#4ade80">${_esc(x.mensaje || 'Aplicado')}</span>`;
            setTimeout(() => _t27Montar(colId), 600);
        } catch (e) {
            m.innerHTML = `<span style="color:#fca5a5">⚠ ${_esc(String(e.message || e))}</span>`;
            b.disabled = false; b.textContent = 'Aplicar Acuerdo 007';
        }
    };
}

async function abrirModalInhabil(col) {
    // Crear backdrop + modal si no existe
    let bg = document.getElementById('modal-inhabil-bg');
    if (!bg) {
        bg = document.createElement('div');
        bg.id = 'modal-inhabil-bg';
        bg.style.cssText = `position:fixed;inset:0;background:rgba(0,0,0,.7);
            z-index:1500;display:flex;align-items:flex-start;justify-content:center;
            padding:16px;overflow-y:auto;backdrop-filter:blur(4px)`;
        bg.innerHTML = `<div id="modal-inhabil-box" style="
            background:#0f1117;border:1px solid rgba(239,68,68,.2);
            border-radius:20px;width:100%;max-width:680px;
            box-shadow:0 30px 80px rgba(0,0,0,.8);overflow:hidden;
            margin:auto;position:relative">
            <div id="modal-inhabil-inner"></div>
        </div>`;
        bg.addEventListener('click', e => { if (e.target === bg) cerrarModalInhabil(); });
        document.body.appendChild(bg);
    }
    document.getElementById('modal-inhabil-inner').innerHTML = _loadingHTML();
    bg.style.display = 'flex';
    document.body.style.overflow = 'hidden';

    try {
        const r = await fetch(`/api/finanzas/situacion/${col.id}`);
        if (!r.ok) throw new Error(r.status);
        const _sit = await r.json();
        if (!colActual || colActual.id !== col.id) return;   // tanda 13: llegó tarde (ya es otro colegiado)
        _modalSit = _sit;
        document.getElementById('modal-inhabil-inner').innerHTML = _renderModal(_modalSit);
        if (typeof CondicionesFracc !== 'undefined' && !_modalSit.califica_fraccionamiento && !_modalSit.plan_activo)
            CondicionesFracc.pintarMinimo('msim-min-linea', _modalSit.total);   // tanda 14
        _initSimulador(_modalSit.total);
        try { _t27Montar(_modalSit.colegiado && _modalSit.colegiado.id); } catch (e) { console.error('[Acuerdo 007]', e); }   // tanda 27
        _startNotifAnim();
    } catch(e) {
        document.getElementById('modal-inhabil-inner').innerHTML =
            `<div style="padding:40px;text-align:center;color:#94a3b8">
                ❌ Error cargando situación. Usa la lista de deudas normal.
             </div>`;
    }
}

function cerrarModalInhabil() {
    const bg = document.getElementById('modal-inhabil-bg');
    if (bg) bg.style.display = 'none';
    document.body.style.overflow = '';
}

/* ── TEMPLATE PRINCIPAL ──────────────────────────────────────────── */
function _renderModal(data) {
    const { colegiado: col, deudas, total, califica_fraccionamiento, plan_activo } = data;
    const campana = null;   // tanda 45: el aviso fijo de finanzas.py se retira

    // Pisos vigentes (tabla) para los textos informativos de este modal. Fallback a literales.
    // Solo DISPLAY — el bloqueo real de creación vive en _recalcFraccSel (selector de deudas).
    _ensureFraccParams();
    const _Pm = _fraccParams || {};
    const MONTO_MIN_D  = (_Pm.monto_minimo != null) ? Number(_Pm.monto_minimo) : 250;
    const CUOTA_MIN_D  = (_Pm.cuota_minima != null) ? Number(_Pm.cuota_minima) : 100;
    const MAX_CUOTAS_D = (_Pm.max_cuotas   != null) ? Number(_Pm.max_cuotas)   : 12;

    // Agrupar deudas por año
    const grupos = {};
    deudas.forEach(d => {
        const m = (d.periodo||'').match(/(\d{4})/);
        const anio = m ? m[1] : 'Sin año';
        if (!grupos[anio]) grupos[anio] = { items:[], subtotal:0 };
        grupos[anio].items.push(d);
        grupos[anio].subtotal += d.balance;
    });
    const anios = Object.keys(grupos).sort((a,b) => parseInt(b)-parseInt(a));
    const aniosMas3 = anios.length > 3;

    return `
    <!-- HEADER -->
    <div style="background:linear-gradient(135deg,rgba(239,68,68,.12),rgba(239,68,68,.04));
                border-bottom:1px solid rgba(239,68,68,.15);padding:20px 24px;
                display:flex;align-items:center;justify-content:space-between">
        <div style="display:flex;align-items:center;gap:14px">
            <div style="width:46px;height:46px;background:linear-gradient(135deg,#dc2626,#ef4444);
                        border-radius:14px;display:flex;align-items:center;justify-content:center;
                        font-size:20px;font-weight:800;color:#fff;flex-shrink:0">
                ${col.nombre.split(' ').slice(0,2).map(n=>n[0]).join('')}
            </div>
            <div>
                <div style="font-size:15px;font-weight:800;color:#fff">${col.nombre}</div>
                <div style="font-size:12px;color:#94a3b8">Mat. ${col.matricula} ·
                    ${col.condicion === 'vitalicio'
                        ? '<span style="background:#f59e0b;color:#000;padding:1px 8px;border-radius:20px;font-size:10px;font-weight:700">VITALICIO</span>'
                        : col.habilitado
                            ? '<span style="background:#16a34a;color:#fff;padding:1px 8px;border-radius:20px;font-size:10px;font-weight:700">HÁBIL</span>'
                            : '<span style="background:#dc2626;color:#fff;padding:1px 8px;border-radius:20px;font-size:10px;font-weight:700">INHÁBIL</span>'
                    }
                    ${col.es_transeunte ? '<span style="background:#8b5cf6;color:#fff;padding:1px 8px;border-radius:20px;font-size:10px;font-weight:700;margin-left:6px">TRANSEÚNTE</span>' : ''}
                </div>
            </div>
        </div>
        <div style="text-align:right">
            <div style="font-size:24px;font-weight:900;color:#f87171">S/ ${total.toFixed(2)}</div>
            <div style="font-size:11px;color:#64748b">${deudas.length} deuda${deudas.length!==1?'s':''} pendiente${deudas.length!==1?'s':''}</div>
        </div>
        <button onclick="cerrarModalInhabil()" style="position:absolute;top:14px;right:14px;
            background:none;border:none;color:#64748b;font-size:22px;cursor:pointer;
            line-height:1;padding:4px">✕</button>
    </div>

    <!-- TABS -->
    <div style="display:flex;border-bottom:1px solid rgba(255,255,255,.06)">
        ${['deuda','fracc','bingazo','beneficios'].map((t,i) => `
        <button onclick="_tabModal('${t}')" id="mtab-${t}"
            style="flex:1;padding:12px;border:none;background:none;cursor:pointer;
                   font-size:12px;font-weight:700;color:${i===0?'#e2e8f0':'#64748b'};
                   border-bottom:2px solid ${i===0?'#ef4444':'transparent'};transition:all .2s">
            ${t==='deuda'?'📋 Deuda':''}${t==='fracc'?'🧮 Fracc.':''}${t==='bingazo'?'🎯 Bingazo':''}${t==='beneficios'?'⭐ Beneficios':''}
        </button>`).join('')}
    </div>

    <!-- BODY -->
    <div style="padding:20px;max-height:60vh;overflow-y:auto" id="modal-tab-body">

        <!-- TAB: DEUDA -->
        <div id="mtab-body-deuda">
            ${campana ? `<div style="background:rgba(245,158,11,.08);border:1px solid rgba(245,158,11,.2);
                border-radius:10px;padding:10px 14px;margin-bottom:14px;display:flex;align-items:center;gap:10px">
                <span style="font-size:20px">🎯</span>
                <div><div style="font-size:12px;font-weight:700;color:#f59e0b">${campana.nombre} — ${Math.round(campana.descuento_pct*100)}% dto.</div>
                <div style="font-size:11px;color:#94a3b8">${campana.descripcion} · Hasta ${campana.fecha_fin}</div></div>
            </div>` : ''}

            <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:10px">
                <div style="font-size:11px;font-weight:700;color:#64748b;text-transform:uppercase;letter-spacing:1px">
                    Deuda consolidada por año
                </div>
                <button onclick="_selTodasModal()" style="font-size:11px;color:#60a5fa;background:none;border:none;cursor:pointer;font-weight:600">
                    ☑ Seleccionar todas
                </button>
            </div>

            ${anios.map((anio,idx) => `
            <div style="margin-bottom:8px;border:1px solid rgba(255,255,255,.07);border-radius:10px;overflow:hidden">
                <div onclick="_toggleAnioModal('manio-${anio}')"
                     style="display:flex;align-items:center;justify-content:space-between;
                            padding:10px 14px;cursor:pointer;background:rgba(255,255,255,.02);
                            user-select:none">
                    <div style="display:flex;align-items:center;gap:8px">
                        <span style="font-size:13px;font-weight:700;color:#e2e8f0">${anio}</span>
                        <span style="font-size:10px;color:#64748b;background:rgba(255,255,255,.06);
                                     padding:2px 8px;border-radius:20px">
                            ${grupos[anio].items.length} concepto${grupos[anio].items.length>1?'s':''}
                        </span>
                    </div>
                    <div style="display:flex;align-items:center;gap:10px">
                        <span style="font-size:13px;font-weight:700;
                            color:${grupos[anio].subtotal>100?'#f87171':'#e2e8f0'}">
                            S/ ${grupos[anio].subtotal.toFixed(2)}
                        </span>
                        <span id="manio-arrow-${anio}" style="color:#64748b;font-size:12px">
                            ${idx<3?'▼':'▶'}
                        </span>
                    </div>
                </div>
                <div id="manio-${anio}" style="display:${idx<3?'block':'none'}">
                    ${grupos[anio].items.map(d => `
                    <div onclick="_togDeudaModal(${d.id})" id="mdeuda-${d.id}"
                         style="display:flex;align-items:center;gap:10px;
                                padding:9px 14px;border-top:1px solid rgba(255,255,255,.04);
                                cursor:pointer;transition:background .15s">
                        <div id="mchk-${d.id}" style="width:18px;height:18px;border-radius:5px;
                             border:2px solid #334155;flex-shrink:0;display:flex;align-items:center;
                             justify-content:center;font-size:11px;transition:all .15s"></div>
                        <div style="flex:1;min-width:0">
                            <div style="font-size:12px;font-weight:600;color:#e2e8f0;
                                        white-space:nowrap;overflow:hidden;text-overflow:ellipsis">
                                ${d.concept}
                            </div>
                            <div style="font-size:10px;color:#64748b">${d.period_label||d.periodo||''}</div>
                        </div>
                        <div style="font-size:13px;font-weight:700;color:#fca5a5;flex-shrink:0">
                            S/ ${d.balance.toFixed(2)}
                        </div>
                    </div>`).join('')}
                </div>
            </div>`).join('')}

            <!-- Botones de acción deuda -->
            <div style="display:grid;gap:8px;margin-top:16px">
                <button onclick="_agregarSeleccionadasAlCarrito()" style="padding:13px;border:none;border-radius:12px;
                    font-size:13px;font-weight:700;cursor:pointer;
                    background:linear-gradient(135deg,#059669,#10b981);color:#fff;
                    display:flex;align-items:center;justify-content:center;gap:8px">
                    🛒 Agregar deudas seleccionadas al carrito de caja
                </button>
                <button onclick="_agregarConstanciaModal()" style="padding:11px;border:none;border-radius:12px;
                    font-size:12px;font-weight:700;cursor:pointer;
                    background:rgba(16,185,129,.1);border:1px solid rgba(16,185,129,.2);color:#4ade80;
                    display:flex;align-items:center;justify-content:center;gap:8px">
                    📜 + Constancia de Habilidad
                    <span style="background:rgba(16,185,129,.2);padding:2px 8px;border-radius:20px">S/ 10</span>
                </button>
                <!-- Pago online — preparado para Izipay -->
                <button onclick="_pagoOnlineModal()" style="padding:11px;border:1px dashed rgba(99,102,241,.3);
                    border-radius:12px;font-size:12px;font-weight:600;cursor:pointer;
                    background:rgba(99,102,241,.05);color:#818cf8;
                    display:flex;align-items:center;justify-content:center;gap:8px">
                    💳 Pago online (Yape / Plin / Tarjeta)
                    <span style="font-size:10px;background:rgba(99,102,241,.15);padding:2px 8px;border-radius:20px">
                        Próximamente — Izipay
                    </span>
                </button>
            </div>
        </div>

        <!-- TAB: FRACCIONAMIENTO -->
        <div id="mtab-body-fracc" style="display:none">
            <!-- Detalle del plan + cuotas (se llena vía /api/caja/fraccionamiento/{id}) -->
            <div id="fracc-detalle-wrap">
                <div style="text-align:center;padding:24px;color:#64748b;font-size:12px">Cargando plan…</div>
            </div>

            <!-- Simulador / empty state (sólo si NO hay plan activo) -->
            <div id="fracc-sim-wrap" style="display:none">
            ${califica_fraccionamiento ? `
            <div style="background:rgba(99,102,241,.06);border:1px solid rgba(99,102,241,.15);
                        border-radius:12px;padding:18px;margin-bottom:16px">
                <div style="font-size:13px;font-weight:700;color:#818cf8;margin-bottom:4px">
                    🧮 Simulador de Plan de Pago (vista previa)
                </div>
                <div style="font-size:10px;color:#64748b;margin-bottom:8px">
                    Calcula sobre el total de deuda. Para crear el plan, usa
                    <strong style="color:#818cf8">"Crear fraccionamiento"</strong> abajo.
                </div>
                <div style="font-size:11px;color:#94a3b8;margin-bottom:16px">
                    Deuda total: <strong style="color:#e2e8f0">S/ ${total.toFixed(2)}</strong> ·
                    Inicial sugerida (20%): <strong style="color:#e2e8f0">S/ ${(total*.2).toFixed(2)}</strong> <span style="color:#64748b">· monto libre</span>
                </div>

                <div style="display:grid;grid-template-columns:1fr 1fr;gap:12px;margin-bottom:14px">
                    <div>
                        <label style="font-size:10px;color:#64748b;display:block;margin-bottom:5px;font-weight:700;text-transform:uppercase;letter-spacing:.5px">
                            Cuota inicial (S/)
                        </label>
                        <input type="number" id="msim-ini"
                            min="${(total*.2).toFixed(2)}" step="10"
                            value="${(total*.2).toFixed(2)}"
                            oninput="_calcSim(${total})"
                            style="width:100%;padding:10px 12px;background:#1e2535;
                                   border:1px solid rgba(99,102,241,.3);border-radius:10px;
                                   color:#fff;font-size:15px;font-weight:700;font-family:inherit">
                    </div>
                    <div>
                        <label style="font-size:10px;color:#64748b;display:block;margin-bottom:5px;font-weight:700;text-transform:uppercase;letter-spacing:.5px">
                            N° de cuotas
                        </label>
                        <select id="msim-n" oninput="_calcSim(${total})"
                            style="width:100%;padding:10px 12px;background:#1e2535;
                                   border:1px solid rgba(99,102,241,.3);border-radius:10px;
                                   color:#fff;font-size:14px;font-family:inherit">
                            ${_fraccNumOpts('cuotas mensuales')}
                        </select>
                    </div>
                </div>

                <div id="msim-result"></div>

                <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-top:14px">
                    <button onclick="_imprimirPlanFracc(${total})"
                        style="padding:11px;border:1px solid rgba(99,102,241,.3);border-radius:10px;
                               font-size:12px;font-weight:700;cursor:pointer;
                               background:rgba(99,102,241,.08);color:#818cf8">
                        🖨️ Imprimir plan
                    </button>
                    <button onclick="_compartirPlanFracc(${total})"
                        style="padding:11px;border:1px solid rgba(16,185,129,.3);border-radius:10px;
                               font-size:12px;font-weight:700;cursor:pointer;
                               background:rgba(16,185,129,.08);color:#4ade80">
                        📤 Compartir plan
                    </button>
                </div>
            </div>` : `
            <!-- Tanda 14: línea sencilla del componente; el texto de abajo es el respaldo si no carga. -->
            <div id="msim-min-linea">
                <div class="cf-min">Fraccionamiento disponible desde S/ ${MONTO_MIN_D.toFixed(2)}; deuda actual S/ ${total.toFixed(2)}.</div>
            </div>`}
            </div>

            <!-- zClaude-77: Crear fraccionamiento (selector de deudas) -->
            <div id="frac-selector-wrap" style="margin-top:16px"></div>

            <!-- Reglamento -->
            <div style="background:rgba(255,255,255,.02);border:1px solid rgba(255,255,255,.06);
                        border-radius:10px;padding:14px">
                <div style="font-size:11px;font-weight:700;color:#64748b;text-transform:uppercase;
                            letter-spacing:1px;margin-bottom:10px">Condiciones del plan</div>
                ${[
                    ['✅',`Deuda mínima: S/ ${MONTO_MIN_D.toFixed(2)}`],
                    ['📌','Cuota inicial SUGERIDA: 20% de la deuda (monto libre, no obligatorio)'],
                    ['📌',`Cuota mensual mínima: S/ ${CUOTA_MIN_D.toFixed(2)}`],
                    ['📌',`Máximo ${MAX_CUOTAS_D} cuotas mensuales`],
                    ['⭐','Al pagar la inicial: habilidad inmediata'],
                ].map(([ico,txt])=>`
                    <div style="display:flex;align-items:flex-start;gap:8px;margin-bottom:6px;font-size:11px;color:#94a3b8">
                        <span>${ico}</span><span>${txt}</span>
                    </div>`).join('')}
                <!-- Tanda 13: la línea de pérdida sale del preset de Condiciones y del parámetro de pérdida;
                     con la pérdida apagada no se muestra. Se rellena también cuando llegan los parámetros. -->
                <div id="cond-linea-perdida">${_htmlLineaPerdida()}</div>
            </div>
        </div>

        <!-- TAB: BINGAZO (zClaude-95b) -->
        <div id="mtab-body-bingazo" style="display:none;padding:8px">
            <div id="bingazo-panel-wrap" style="min-height:120px">
                <div style="text-align:center;padding:24px;color:#64748b;font-size:12px">
                    Selecciona la pestaña Bingazo para cargar el estado.
                </div>
            </div>
        </div>

        <!-- TAB: BENEFICIOS -->
        <div id="mtab-body-beneficios" style="display:none">
            <div style="text-align:center;margin-bottom:20px">
                <div style="font-size:14px;font-weight:700;color:#e2e8f0;margin-bottom:4px">
                    Al regularizarse, ${col.nombre.split(' ')[0]} recupera:
                </div>
                <div style="font-size:12px;color:#64748b">Beneficios exclusivos para colegiados hábiles</div>
            </div>

            <!-- Notificaciones animadas -->
            <div style="background:#0a0d16;border-radius:16px;padding:14px;margin-bottom:18px;min-height:120px">
                <div style="font-size:10px;color:#334155;text-align:center;margin-bottom:8px;
                            text-transform:uppercase;letter-spacing:1px;font-weight:700">
                    Vista previa de notificaciones
                </div>
                <div id="modal-notifs-wrap" style="position:relative;min-height:80px;display:flex;align-items:center">
                    ${[
                        ['⚠️','Vencimiento mañana','Declaración tributaria de "Panadería Camilo" vence el 20/02'],
                        ['🎓','GRATIS para ti','Conferencia 3h: Reforma Tributaria 2026 — hoy 6pm'],
                        ['💼','Convocatoria abierta',`Contadores para proyecto minero${_inst().region ? ' en ' + _inst().region : ''} — toda edad`],
                        ['✅','Tu constancia está lista','Constancia de Habilidad disponible. Toca para descargar PDF.'],
                        ['🚨','Aviso laboral URGENTE','Estudio contable requiere tributarista — incorporación inmediata'],
                    ].map((n,i)=>`
                    <div class="modal-notif" data-idx="${i}"
                         style="position:absolute;inset:0;display:flex;align-items:center;gap:10px;
                                background:rgba(255,255,255,.04);border:1px solid rgba(255,255,255,.07);
                                border-radius:12px;padding:12px;opacity:0;transition:opacity .5s ease">
                        <div style="width:36px;height:36px;border-radius:10px;flex-shrink:0;
                                    background:rgba(255,255,255,.06);display:flex;align-items:center;
                                    justify-content:center;font-size:18px">${n[0]}</div>
                        <div>
                            <div style="font-size:12px;font-weight:700;color:#fff;margin-bottom:2px">${n[1]}</div>
                            <div style="font-size:11px;color:#64748b;line-height:1.3">${n[2]}</div>
                        </div>
                    </div>`).join('')}
                </div>
            </div>

            <!-- Beneficios lista -->
            <div style="display:grid;gap:8px">
                ${[
                    ['#f59e0b','ph-calendar-check','Alertas tributarias personalizadas','Vencimientos de tus clientes directo al celular'],
                    ['#818cf8','ph-graduation-cap','Capacitaciones gratuitas','Conferencias y talleres exclusivos para hábiles'],
                    ['#4ade80','ph-briefcase','Bolsa laboral exclusiva','Empleos y proyectos disponibles solo para ti'],
                    ['#f87171','ph-certificate','Constancia de Habilidad en minutos','PDF oficial al instante · S/ 10'],
                    ['#60a5fa','ph-shield-check','Respaldo legal del colegio','Representación ante organismos reguladores'],
                ].map(([color,ico,title,desc])=>`
                <div style="display:flex;align-items:center;gap:12px;background:rgba(255,255,255,.02);
                            border:1px solid rgba(255,255,255,.06);border-radius:12px;padding:12px 14px">
                    <div style="width:38px;height:38px;border-radius:10px;background:${color}18;
                                display:flex;align-items:center;justify-content:center;flex-shrink:0">
                        <i class="ph ${ico}" style="font-size:20px;color:${color}"></i>
                    </div>
                    <div>
                        <div style="font-size:12px;font-weight:700;color:#e2e8f0">${title}</div>
                        <div style="font-size:11px;color:#64748b">${desc}</div>
                    </div>
                </div>`).join('')}
            </div>
        </div>

    </div><!-- /body -->
    `;
}

/* ── TABS ────────────────────────────────────────────────────────── */
function _tabModal(tab) {
    ['deuda','fracc','bingazo','beneficios'].forEach(t => {
        const btn  = document.getElementById(`mtab-${t}`);
        const body = document.getElementById(`mtab-body-${t}`);
        const active = t === tab;
        if (btn)  { btn.style.color = active ? '#e2e8f0' : '#64748b'; btn.style.borderBottomColor = active ? '#ef4444' : 'transparent'; }
        if (body) body.style.display = active ? 'block' : 'none';
    });
    if (tab === 'beneficios') _startNotifAnim();
    if (tab === 'fracc' && _modalSit) {
        _calcSim(_modalSit.total);
        _loadFraccDetalle(_modalSit.colegiado?.id);
    }
}

/* ══════════════════════════════════════════════════════════════════
   FRACCIONAMIENTO — detalle del plan + cuotas (zClaude-69)
   ══════════════════════════════════════════════════════════════════ */
let _fraccData = null;          // { plan, cuotas } del último fetch

async function _loadFraccDetalle(colegiadoId, wrapSel = '#fracc-detalle-wrap') {
    if (!colegiadoId) return;
    const wrap = document.querySelector(wrapSel);
    const sim  = document.getElementById('fracc-sim-wrap'); // sólo existe en el modal de tabs
    if (!wrap) return;
    wrap.innerHTML = '<div style="text-align:center;padding:24px;color:#64748b;font-size:12px">Cargando plan…</div>';

    try {
        const r = await fetch(`/api/caja/fraccionamiento/${colegiadoId}`);
        if (!r.ok) throw new Error('http ' + r.status);
        _fraccData = await r.json();
    } catch (e) {
        console.warn('[CAJA] Error cargando fraccionamiento:', e);
        wrap.innerHTML = '<div style="text-align:center;padding:24px;color:#f87171;font-size:12px">⚠ No se pudo cargar el plan</div>';
        return;
    }

    if (!_fraccData || !_fraccData.plan) {
        wrap.innerHTML = '';
        if (sim) sim.style.display = 'block';
        return;
    }
    if (sim) sim.style.display = 'none';
    wrap.innerHTML = _renderFraccDetalle(_fraccData, wrapSel);
    _bindFraccCheckboxes(wrapSel);
}

function _renderFraccDetalle(data, wrapSel = '#fracc-detalle-wrap') {
    const p = data.plan;
    const cs = data.cuotas || [];
    const fmt = n => 'S/ ' + (Number(n) || 0).toFixed(2);
    const fmtFecha = iso => {
        if (!iso) return '—';
        const [a, m, d] = iso.split('-');
        return `${d}/${m}/${a}`;
    };
    // Tanda 8: la próxima es la primera cuota IMPAGA (la cabecera puede estar desactualizada).
    const _sig = cs.find(c => !c.pagada);
    const proxima = _sig
        ? `${Number(_sig.numero) === 0 ? 'Inicial' : 'N° ' + _sig.numero} — ${fmtFecha(_sig.fecha_vencimiento)}`
        : (cs.length ? '—' : (p.proxima_cuota_fecha ? fmtFecha(p.proxima_cuota_fecha) : '—'));
    const cuotasPagadas = cs.filter(c => c.pagada).length;

    const filas = cs.map(c => {
        const tieneDebt = !!c.debt_id;
        const seleccionable = !c.pagada && tieneDebt;
        const cls = c.pagada ? 'fc-pagada' : (c.estado === 'vencida' ? 'fc-vencida' : 'fc-pendiente');
        const estadoTxt = c.pagada ? 'Pagada' : (c.estado === 'vencida' ? 'Vencida' : 'Pendiente');
        const chk = seleccionable
            ? `<input type="checkbox" class="fc-chk" data-debt-id="${c.debt_id}" data-monto="${c.monto}" data-num="${c.numero}" data-fracc="${p.numero_solicitud}">`
            : `<input type="checkbox" disabled>`;
        return `<tr class="${cls}" data-num="${c.numero}">
            <td style="padding:6px 8px;border-bottom:1px solid #222;text-align:center">${chk}</td>
            <td style="padding:6px 8px;border-bottom:1px solid #222">${c.numero}</td>
            <td style="padding:6px 8px;border-bottom:1px solid #222;text-align:right">${fmt(c.monto)}</td>
            <td style="padding:6px 8px;border-bottom:1px solid #222">${fmtFecha(c.fecha_vencimiento)}</td>
            <td style="padding:6px 8px;border-bottom:1px solid #222">
                <span class="fc-estado">${estadoTxt}</span>${!tieneDebt && !c.pagada ? ' <span style="color:#64748b">·sin enlace</span>' : ''}
            </td>
        </tr>`;
    }).join('');

    return `
    <style>
        ${wrapSel} .fracc-resumen { padding:12px 14px; background:#1a1a1a; border-radius:10px; margin-bottom:12px; border:1px solid rgba(96,165,250,.15); }
        ${wrapSel} .fracc-numero  { font-weight:800; color:#60a5fa; margin-bottom:8px; font-size:13px; letter-spacing:.3px; }
        ${wrapSel} .fracc-grid    { display:grid; grid-template-columns:1fr 1fr; gap:8px 12px; font-size:12px; }
        ${wrapSel} .fracc-grid label { display:block; color:#64748b; font-size:10px; margin-bottom:2px; text-transform:uppercase; letter-spacing:.5px; }
        ${wrapSel} .fracc-grid strong { color:#e2e8f0; font-size:13px; }
        ${wrapSel} .fracc-cuotas  { width:100%; border-collapse:collapse; font-size:12px; margin-top:4px; }
        ${wrapSel} .fracc-cuotas th { padding:6px 8px; border-bottom:1px solid #333; text-align:left; color:#94a3b8; font-weight:700; font-size:10px; text-transform:uppercase; letter-spacing:.5px; }
        ${wrapSel} tr.fc-pagada    { opacity:.45; text-decoration:line-through; }
        ${wrapSel} tr.fc-vencida .fc-estado { color:#f87171; font-weight:700; }
        ${wrapSel} tr.fc-pendiente .fc-estado { color:#a3a3a3; }
        ${wrapSel} .fracc-bottom  { display:flex; justify-content:space-between; align-items:center; margin-top:14px; padding:10px 12px; background:rgba(99,102,241,.06); border-radius:10px; }
        ${wrapSel} .fracc-bottom strong#fcTotalSel { color:#818cf8; font-size:14px; }
        ${wrapSel} button#fcBtnAgregar { padding:9px 16px; border:none; border-radius:8px; background:linear-gradient(135deg,#059669,#10b981); color:#fff; font-weight:700; font-size:12px; cursor:pointer; }
        ${wrapSel} button#fcBtnAgregar:disabled { opacity:.4; cursor:not-allowed; }
    </style>

    <div class="fracc-resumen">
        <div class="fracc-numero">📋 ${p.numero_solicitud || 'Plan'} · ${p.estado}</div>
        <div class="fracc-grid">
            <div><label>Saldo pendiente</label><strong>${fmt(p.saldo_pendiente)}</strong></div>
            <div><label>Cuotas pagadas</label><strong>${cuotasPagadas} de ${cs.length}</strong></div>
            <div><label>Próxima cuota</label><strong>${proxima}</strong></div>
            <div><label>Cuotas atrasadas</label><strong style="color:${(p.cuotas_atrasadas||0) > 0 ? '#f87171' : '#e2e8f0'}">${p.cuotas_atrasadas || 0}</strong></div>
        </div>
    </div>

    <table class="fracc-cuotas">
        <thead>
            <tr>
                <th style="width:32px;text-align:center"><input type="checkbox" id="fcSelAll"></th>
                <th>N°</th>
                <th style="text-align:right">Monto</th>
                <th>Vence</th>
                <th>Estado</th>
            </tr>
        </thead>
        <tbody>
            ${filas || '<tr><td colspan="5" style="padding:14px;text-align:center;color:#64748b">Sin cuotas</td></tr>'}
        </tbody>
    </table>

    <div class="fracc-bottom">
        <span style="font-size:12px;color:#94a3b8">Seleccionado: <strong id="fcTotalSel">S/ 0.00</strong></span>
        <button id="fcBtnAgregar" disabled>🛒 Agregar al carrito</button>
    </div>`;
}

function _bindFraccCheckboxes(wrapSel = '#fracc-detalle-wrap') {
    const wrap = document.querySelector(wrapSel);
    if (!wrap) return;
    const all  = wrap.querySelector('#fcSelAll');
    const chks = Array.from(wrap.querySelectorAll('.fc-chk'));
    const tot  = wrap.querySelector('#fcTotalSel');
    const btn  = wrap.querySelector('#fcBtnAgregar');
    if (!chks.length) return;

    const recalc = () => {
        let s = 0;
        chks.forEach(c => { if (c.checked) s += parseFloat(c.dataset.monto || 0); });
        if (tot) tot.textContent = 'S/ ' + s.toFixed(2);
        if (btn) btn.disabled = s <= 0;
    };

    chks.forEach(c => c.addEventListener('change', recalc));
    if (all) {
        all.addEventListener('change', () => {
            chks.forEach(c => { if (!c.disabled) c.checked = all.checked; });
            recalc();
        });
    }
    if (btn) btn.addEventListener('click', () => _fcAgregarCarrito(wrapSel));
    recalc();
}

function _fcAgregarCarrito(wrapSel = '#fracc-detalle-wrap') {
    const wrap = document.querySelector(wrapSel);
    if (!wrap) return;
    const chks = Array.from(wrap.querySelectorAll('.fc-chk'));
    let agregadas = 0;
    chks.forEach(c => {
        if (!c.checked) return;
        const did = parseInt(c.dataset.debtId);
        if (!did) return;
        if (carrito.some(i => i.tipo === 'deuda' && i.deuda_id === did)) return;
        const monto = parseFloat(c.dataset.monto || 0);
        const num   = c.dataset.num;
        const sol   = c.dataset.fracc;
        carrito.push({
            tipo: 'deuda',
            deuda_id: did,
            descripcion: `Cuota N°${num} fraccionamiento ${sol}`,
            monto: monto,
            saldo: monto,
        });
        agregadas++;
    });
    if (!agregadas) {
        toast('No se agregó ninguna cuota', 'warn');
        return;
    }
    renderCarrito();
    toast(`${agregadas} cuota${agregadas !== 1 ? 's' : ''} agregada${agregadas !== 1 ? 's' : ''} al carrito`, 'ok');
    // Solo cerrar el modal de tabs si estamos dentro de él
    if (wrapSel === '#fracc-detalle-wrap') {
        cerrarModalInhabil();
    }
}

/* ── SIMULADOR ───────────────────────────────────────────────────── */
function _calcSim(total) {
    const ini = parseFloat(document.getElementById('msim-ini')?.value || 0);
    const n   = parseInt(document.getElementById('msim-n')?.value || 3);
    const res = document.getElementById('msim-result');
    if (!res) return;

    _ensureFraccParams();
    const _P = _fraccParams || {};
    const CUOTA_MIN = (_P.cuota_minima != null) ? Number(_P.cuota_minima) : 100;
    const minIni = Math.ceil(total * 0.20);   // SUGERENCIA (fórmula congelada: ceil del 20%)
    const saldo = total - ini;
    const _rep = _repartoEntero(saldo, n);
    const cuota = _rep.regular;
    if (cuota < CUOTA_MIN) {
        res.innerHTML = `<div style="color:#f87171;font-size:12px;text-align:center;padding:8px">
            ⚠ ${_txtAvisoCuotaMin(saldo, CUOTA_MIN, _maxCuotasParam())}</div>`;
        return;
    }
    // Inicial de monto LIBRE: advertencia suave, el plan SE MUESTRA igual.
    const _warnIni = (ini < minIni)
        ? `<div style="color:#f59e0b;font-size:11px;text-align:center;margin-bottom:4px">⚠ Inicial bajo el sugerido (S/ ${minIni.toFixed(2)}) — se registra igual.</div>`
        : '';

    // Generar cronograma
    const hoy = new Date();
    const meses = ['Ene','Feb','Mar','Abr','May','Jun','Jul','Ago','Sep','Oct','Nov','Dic'];
    const cuotas = [];
    for (let i = 1; i <= n; i++) {
        const d = new Date(hoy.getFullYear(), hoy.getMonth() + i, _diaVencFracc());
        cuotas.push({ num: i, fecha: `${meses[d.getMonth()]} ${d.getFullYear()}`, monto: _rep.montos[i - 1] });
    }

    res.innerHTML = _warnIni + `
        <div style="background:rgba(99,102,241,.08);border-radius:10px;overflow:hidden">
            <div style="display:grid;grid-template-columns:1fr 1fr 1fr;text-align:center;
                        padding:14px;border-bottom:1px solid rgba(255,255,255,.06)">
                <div>
                    <div style="font-size:10px;color:#64748b">Inicial hoy</div>
                    <div style="font-size:18px;font-weight:800;color:#818cf8">S/ ${ini.toFixed(2)}</div>
                </div>
                <div>
                    <div style="font-size:10px;color:#64748b">Cuotas</div>
                    <div style="font-size:18px;font-weight:800;color:#818cf8">${n}</div>
                </div>
                <div>
                    <div style="font-size:10px;color:#64748b">Total</div>
                    <div style="font-size:18px;font-weight:800;color:#e2e8f0">S/ ${total.toFixed(2)}</div>
                </div>
            </div>
            <div style="padding:8px 14px 0">${_bloquePlanTxt(ini, _rep)}</div>
            <div style="padding:12px 14px">
                <div style="font-size:10px;font-weight:700;color:#64748b;text-transform:uppercase;
                            letter-spacing:1px;margin-bottom:8px">Cronograma de cuotas</div>
                ${cuotas.map(c=>`
                <div style="display:flex;justify-content:space-between;align-items:center;
                            padding:6px 0;border-bottom:1px solid rgba(255,255,255,.04);font-size:12px">
                    <div style="display:flex;align-items:center;gap:8px">
                        <span style="width:20px;height:20px;background:rgba(99,102,241,.2);
                                     border-radius:50%;display:inline-flex;align-items:center;
                                     justify-content:center;font-size:10px;font-weight:700;color:#818cf8">
                            ${c.num}
                        </span>
                        <span style="color:#94a3b8">${c.fecha}</span>
                    </div>
                    <span style="font-weight:700;color:#e2e8f0">${_soles(c.monto)}</span>
                </div>`).join('')}
            </div>
            <div style="padding:10px 14px;background:rgba(74,222,128,.06);
                        border-top:1px solid rgba(74,222,128,.1);font-size:11px;color:#4ade80;text-align:center">
                ⭐ Pagando la inicial hoy → habilidad inmediata · Constancia disponible al instante
            </div>
        </div>`;
}

/* ── IMPRIMIR / COMPARTIR PLAN ────────────────────────────────────── */
function _imprimirPlanFracc(total) {
    const ini = parseFloat(document.getElementById('msim-ini')?.value || Math.ceil(total*0.2));
    const n   = parseInt(document.getElementById('msim-n')?.value || 3);
    if (!_modalSit) return;
    const col = _modalSit.colegiado;
    const _rep = _repartoEntero(total - ini, n);
    const hoy = new Date();
    const meses = ['Enero','Febrero','Marzo','Abril','Mayo','Junio','Julio','Agosto','Septiembre','Octubre','Noviembre','Diciembre'];

    const cuotas = [];
    for (let i = 1; i <= n; i++) {
        const d = new Date(hoy.getFullYear(), hoy.getMonth() + i, _diaVencFracc());
        cuotas.push({ num: i, mes: `${meses[d.getMonth()]} ${d.getFullYear()}`, monto: _soles(_rep.montos[i - 1]).replace('S/ ', '') });
    }

    const w = window.open('', '_blank', 'width=600,height=700');
    w.document.write(`<!DOCTYPE html><html><head>
    <meta charset="UTF-8"><title>Plan de Fraccionamiento</title>
    <style>
        body{font-family:Arial,sans-serif;padding:30px;color:#111;max-width:560px;margin:auto}
        h2{color:#1e3a5f;border-bottom:2px solid #1e3a5f;padding-bottom:8px}
        .info{background:#f8fafc;border:1px solid #e2e8f0;border-radius:8px;padding:14px;margin:16px 0}
        table{width:100%;border-collapse:collapse;margin-top:14px}
        th{background:#1e3a5f;color:#fff;padding:8px 12px;text-align:left;font-size:12px}
        td{padding:8px 12px;border-bottom:1px solid #e2e8f0;font-size:13px}
        .total{font-weight:700;font-size:16px;color:#1e3a5f}
        .footer{margin-top:24px;font-size:11px;color:#64748b;border-top:1px solid #e2e8f0;padding-top:12px}
        @media print{button{display:none}}
    </style></head><body>
    <h2>📋 Propuesta de Plan de Fraccionamiento</h2>
    <div class="info">
        <strong>${col.nombre}</strong><br>
        Matrícula: ${col.matricula}<br>
        Deuda total: <strong>S/ ${total.toFixed(2)}</strong><br>
        Plan: <strong>${_txtCuotas(_rep)}</strong><br>
        ${_txtCuadre(ini, _rep)}<br>
        Fecha: ${hoy.toLocaleDateString('es-PE',{day:'2-digit',month:'long',year:'numeric'})}
    </div>
    <table>
        <tr><th>#</th><th>Vencimiento</th><th>Monto</th></tr>
        <tr><td><strong>0</strong></td><td><strong>Inicial — hoy</strong></td><td><strong>S/ ${ini.toFixed(2)}</strong></td></tr>
        ${cuotas.map(c=>`<tr><td>${c.num}</td><td>${c.mes} (día ${_diaVencFracc()})</td><td>S/ ${c.monto}</td></tr>`).join('')}
        <tr style="background:#f8fafc"><td colspan="2" class="total">TOTAL</td><td class="total">S/ ${total.toFixed(2)}</td></tr>
    </table>
    <div style="margin-top:16px;background:#f0fdf4;border:1px solid #bbf7d0;border-radius:6px;padding:12px;font-size:12px">
        ✅ Al pagar la cuota inicial, el colegiado recupera su condición de <strong>HÁBIL</strong> de forma inmediata.
    </div>
    <div class="footer">
        ${_escInst(_inst().nombre)} · Propuesta sujeta a aprobación del Consejo Directivo<br>
        Máx. 12 cuotas · Cuota mínima S/ 100 · Vigencia del plan: 30 días
    </div>
    <br><button onclick="window.print()" style="padding:10px 20px;background:#1e3a5f;color:#fff;border:none;border-radius:6px;font-size:14px;cursor:pointer">🖨️ Imprimir</button>
    </body></html>`);
    w.document.close();
}

function _compartirPlanFracc(total) {
    const ini = parseFloat(document.getElementById('msim-ini')?.value || Math.ceil(total*0.2));
    const n   = parseInt(document.getElementById('msim-n')?.value || 3);
    const _rep = _repartoEntero(total - ini, n);
    const col = _modalSit?.colegiado;
    const texto = `📋 *Propuesta de Fraccionamiento ${_inst().corto}*\n\n` +
        `Colegiado: ${col?.nombre}\nDeuda total: S/ ${total.toFixed(2)}\n\n` +
        `✅ Cuota inicial: S/ ${ini.toFixed(2)}\n` +
        `📅 ${_txtCuotas(_rep)}\n` +
        `${_txtCuadre(ini, _rep)}\n\n` +
        `Al pagar la inicial recuperas tu habilidad de inmediato.\n` +
        `Mayor info: ${_inst().corto} Oficina Principal.`;
    if (navigator.share) {
        navigator.share({ title: `Plan de Fraccionamiento ${_inst().corto}`, text: texto });
    } else {
        navigator.clipboard.writeText(texto);
        toast('Plan copiado al portapapeles — pega en WhatsApp', 'ok');
    }
}

/* ── SELECCIÓN DE DEUDAS ─────────────────────────────────────────── */
const _deudaSel = new Set();

function _togDeudaModal(id) {
    const row = document.getElementById(`mdeuda-${id}`);
    const chk = document.getElementById(`mchk-${id}`);
    if (_deudaSel.has(id)) {
        _deudaSel.delete(id);
        if (chk) { chk.style.background=''; chk.style.borderColor='#334155'; chk.textContent=''; }
        if (row) row.style.background='';
    } else {
        _deudaSel.add(id);
        if (chk) { chk.style.background='#059669'; chk.style.borderColor='#059669'; chk.textContent='✓'; }
        if (row) row.style.background='rgba(5,150,105,.06)';
    }
}

function _selTodasModal() {
    if (!_modalSit) return;
    _modalSit.deudas.forEach(d => {
        _deudaSel.add(d.id);
        const chk = document.getElementById(`mchk-${d.id}`);
        const row = document.getElementById(`mdeuda-${d.id}`);
        if (chk) { chk.style.background='#059669'; chk.style.borderColor='#059669'; chk.textContent='✓'; }
        if (row) row.style.background='rgba(5,150,105,.06)';
    });
}

function _agregarSeleccionadasAlCarrito() {
    if (!_modalSit || _deudaSel.size === 0) {
        toast('Selecciona al menos una deuda', 'warn'); return;
    }
    let agregadas = 0;
    _modalSit.deudas.forEach(d => {
        if (!_deudaSel.has(d.id)) return;
        // No duplicar si ya está en el carrito
        if (carrito.some(i => i.tipo==='deuda' && i.deuda_id===d.id)) return;
        carrito.push({
            tipo: 'deuda', deuda_id: d.id,
            descripcion: `${d.concept} ${d.period_label||d.periodo||''}`.trim(),
            monto: d.balance,
            saldo: d.balance,
        });
        agregadas++;
    });
    renderCarrito();
    toast(`${agregadas} deuda${agregadas!==1?'s':''} agregada${agregadas!==1?'s':''} al carrito`, 'ok');
    cerrarModalInhabil();
}

function _agregarConstanciaModal() {
    const conc = conceptosDisp.find(c =>
        (c.nombre||'').toLowerCase().includes('constancia') ||
        (c.nombre||'').toLowerCase().includes('habilidad')
    );
    if (conc) {
        agregarConcepto(conc);
    } else {
        carrito.push({ tipo:'concepto', concepto_id:null,
            descripcion:'Constancia de Habilidad Profesional', monto:10.00 });
        renderCarrito();
    }
    toast('Constancia de Habilidad S/ 10 agregada al carrito', 'ok');
}

function _pagoOnlineModal() {
    toast('Integración Izipay pendiente de credenciales — usa pago presencial', 'warn');
    // TODO: window.open(urlIzipay, '_blank');
}

/* ── TOGGLE AÑO ──────────────────────────────────────────────────── */
function _toggleAnioModal(id) {
    const el  = document.getElementById(id);
    const anio = id.replace('manio-','');
    const arr = document.getElementById(`manio-arrow-${anio}`);
    if (!el) return;
    const open = el.style.display === 'none';
    el.style.display = open ? 'block' : 'none';
    if (arr) arr.textContent = open ? '▼' : '▶';
}

/* ── ANIMACIÓN NOTIFICACIONES ────────────────────────────────────── */
let _notifTimer = null;
let _notifIdx = 0;

function _startNotifAnim() {
    clearInterval(_notifTimer);
    const items = document.querySelectorAll('.modal-notif');
    if (!items.length) return;
    items.forEach(el => { el.style.opacity = '0'; });
    _notifIdx = 0;
    const show = () => {
        items.forEach(el => { el.style.opacity = '0'; });
        const cur = items[_notifIdx % items.length];
        if (cur) cur.style.opacity = '1';
        _notifIdx++;
    };
    show();
    _notifTimer = setInterval(show, 3200);
}

function _initSimulador(total) {
    // Calcular resultado inicial si ya está en tab fracc
    setTimeout(() => _calcSim(total), 100);
}

/* ── LOADING SKELETON ────────────────────────────────────────────── */
function _loadingHTML() {
    return `<div style="padding:40px;text-align:center">
        <div style="width:40px;height:40px;border:3px solid rgba(239,68,68,.2);
                    border-top-color:#ef4444;border-radius:50%;
                    animation:spin .8s linear infinite;margin:0 auto 12px"></div>
        <div style="color:#64748b;font-size:13px">Cargando situación del colegiado…</div>
        <style>@keyframes spin{to{transform:rotate(360deg)}}</style>
    </div>`;
}


/* ── CARRITO DE FRACCIONAMIENTO ────────────────────────────────────────────── */
/* ══════════════════════════════════════════════════════════════════
   MEJORAS AL MODAL INHÁBIL — CAJA
   
   INTEGRACIÓN: Pegar al final del modal_inactivo_caja.js existente
   (reemplaza o complementa las funciones duplicadas)
   
   NUEVAS FEATURES:
   1. Botón flotante "👁 Situación" — reabre modal sin rebuscar
   2. Fraccionamiento → carrito con resumen completo
   3. Historial de últimas 3 consultas (sessionStorage)
   ══════════════════════════════════════════════════════════════════ */

/* ── 1. BOTÓN FLOTANTE "VER SITUACIÓN" ───────────────────────────
   Aparece junto al badge INHÁBIL cuando hay un colegiado inhábil activo.
   Permite reabrir el modal sin volver a buscar.
   ─────────────────────────────────────────────────────────────── */

function _crearBotonSituacion(col) {
    // Remover botón anterior si existe
    const prev = document.getElementById('btn-sit-flotante');
    if (prev) prev.remove();

    const btn = document.createElement('button');
    btn.id = 'btn-sit-flotante';
    btn.innerHTML = `<span style="font-size:14px">📋</span> Ver situación completa`;
    btn.style.cssText = `
        display:inline-flex;align-items:center;gap:6px;
        margin-left:8px;padding:5px 12px;
        background:rgba(239,68,68,.15);border:1px solid rgba(239,68,68,.3);
        color:#f87171;border-radius:20px;font-size:11px;font-weight:700;
        cursor:pointer;transition:all .2s;vertical-align:middle;
        font-family:inherit;
    `;
    btn.onmouseenter = () => { btn.style.background='rgba(239,68,68,.25)'; };
    btn.onmouseleave = () => { btn.style.background='rgba(239,68,68,.15)'; };
    btn.onclick = () => abrirModalInhabil(col);

    // Insertar después del badge INHÁBIL
    const badge = document.getElementById('colBadge');
    if (badge && badge.parentNode) {
        badge.parentNode.insertBefore(btn, badge.nextSibling);
    }
}

function _removerBotonSituacion() {
    const btn = document.getElementById('btn-sit-flotante');
    if (btn) btn.remove();
}

/* ── PARCHAR selCol y limpiarCol para manejar el botón flotante ── */
// Guardamos referencias a las funciones originales
const _selColOriginal = window.selCol;
const _limpiarColOriginal = window.limpiarCol;

window.selCol = function(col) {
    _selColOriginal(col);
    if (!col.habilitado) {
        _crearBotonSituacion(col);
        _guardarEnHistorial(col);
    } else {
        _removerBotonSituacion();
    }
};

window.limpiarCol = function() {
    _limpiarColOriginal();
    _removerBotonSituacion();
    cerrarModalInhabil();
};


/* ── 2. HISTORIAL ÚLTIMAS 3 CONSULTAS ────────────────────────────
   Guardado en sessionStorage. Botón flotante en esquina.
   ─────────────────────────────────────────────────────────────── */

function _guardarEnHistorial(col) {
    let hist = JSON.parse(sessionStorage.getItem('caja_inactivos_hist') || '[]');
    // Evitar duplicados
    hist = hist.filter(c => c.id !== col.id);
    hist.unshift({
        id: col.id,
        nombre: col.apellidos_nombres,
        matricula: col.codigo_matricula,
        deuda: col.total_deuda,
        ts: Date.now()
    });
    hist = hist.slice(0, 3); // máx 3
    sessionStorage.setItem('caja_inactivos_hist', JSON.stringify(hist));
    _actualizarBtnHistorial();
}

function _actualizarBtnHistorial() {
    let btn = document.getElementById('btn-hist-inactivos');
    const hist = JSON.parse(sessionStorage.getItem('caja_inactivos_hist') || '[]');
    if (!hist.length) return;

    if (!btn) {
        btn = document.createElement('div');
        btn.id = 'btn-hist-inactivos';
        btn.style.cssText = `
            position:fixed;bottom:80px;right:16px;z-index:1400;
            background:#1e2535;border:1px solid rgba(239,68,68,.3);
            border-radius:14px;overflow:hidden;box-shadow:0 8px 30px rgba(0,0,0,.5);
            min-width:220px;
        `;
        document.body.appendChild(btn);
    }

    btn.innerHTML = `
        <div style="padding:10px 14px;background:rgba(239,68,68,.08);
                    border-bottom:1px solid rgba(239,68,68,.15);
                    display:flex;align-items:center;justify-content:space-between">
            <span style="font-size:11px;font-weight:700;color:#f87171;
                         text-transform:uppercase;letter-spacing:.5px">
                ⏱ Consultas recientes
            </span>
            <button onclick="document.getElementById('btn-hist-inactivos').style.display='none'"
                style="background:none;border:none;color:#64748b;cursor:pointer;font-size:14px;padding:0">✕</button>
        </div>
        ${hist.map(c => `
        <div onclick="_reabrirDesdeHistorial(${c.id})"
             style="padding:10px 14px;cursor:pointer;border-bottom:1px solid rgba(255,255,255,.04);
                    transition:background .15s;display:flex;align-items:center;gap:10px"
             onmouseenter="this.style.background='rgba(255,255,255,.04)'"
             onmouseleave="this.style.background=''">
            <div style="width:32px;height:32px;background:rgba(239,68,68,.15);border-radius:10px;
                        display:flex;align-items:center;justify-content:center;
                        font-size:11px;font-weight:800;color:#f87171;flex-shrink:0">
                ${c.nombre.split(' ').slice(0,2).map(n=>n[0]).join('')}
            </div>
            <div style="flex:1;min-width:0">
                <div style="font-size:11px;font-weight:700;color:#e2e8f0;
                            white-space:nowrap;overflow:hidden;text-overflow:ellipsis">
                    ${c.nombre.split(' ').slice(0,3).join(' ')}
                </div>
                <div style="font-size:10px;color:#64748b">
                    Mat. ${c.matricula} · S/ ${c.deuda.toFixed(2)}
                </div>
            </div>
            <span style="font-size:10px;color:#ef4444;background:rgba(239,68,68,.1);
                         padding:2px 6px;border-radius:10px;font-weight:700;flex-shrink:0">
                INHÁBIL
            </span>
        </div>`).join('')}
    `;
}

async function _reabrirDesdeHistorial(colId) {
    // Abrir modal directamente con el ID
    const fakeCol = { id: colId, habilitado: false };
    abrirModalInhabil(fakeCol);
}

// Inicializar historial al cargar
document.addEventListener('DOMContentLoaded', () => {
    setTimeout(_actualizarBtnHistorial, 500);
});


/* ── 3. FRACCIONAMIENTO → CARRITO ────────────────────────────────
   Reemplaza la función _renderModal para agregar botón de fracc al carrito
   ─────────────────────────────────────────────────────────────── */

// Sobreescribir el botón de acción de fraccionamiento en el tab
// Inyectado después de que el modal está renderizado

const _tabModalOriginal = window._tabModal;
window._tabModal = function(tab) {
    _tabModalOriginal(tab);
    if (tab === 'fracc') {
        // Añadir botón "Cobrar inicial ahora" si no existe
        setTimeout(() => _inyectarBotonCobroFracc(), 100);
    }
};

function _inyectarBotonCobroFracc() {
    if (document.getElementById('btn-cobrar-fracc-ini')) return;
    const simResult = document.getElementById('msim-result');
    if (!simResult || !_modalSit?.califica_fraccionamiento) return;

    const btnDiv = document.createElement('div');
    btnDiv.id = 'btn-cobrar-fracc-ini';
    btnDiv.style.cssText = 'margin-top:14px;display:grid;gap:8px';
    btnDiv.innerHTML = `
        <button onclick="_agregarFraccAlCarrito()"
            style="padding:13px;border:1px solid rgba(124,58,237,.4);border-radius:12px;
                   font-size:13px;font-weight:700;cursor:pointer;width:100%;
                   background:rgba(124,58,237,.08);color:#a78bfa;
                   display:flex;align-items:center;justify-content:center;gap:8px;
                   font-family:inherit">
            🧮 Solo simular (no crea el plan)
        </button>
        <div style="font-size:10px;color:#64748b;text-align:center">
            El simulador es solo vista previa. Para crear el plan, usa
            <strong style="color:#a78bfa">"Crear fraccionamiento"</strong> abajo.
        </div>
    `;
    simResult.parentNode.appendChild(btnDiv);
}

function _agregarFraccAlCarrito() {
    if (!_modalSit) return;
    const ini = parseFloat(document.getElementById('msim-ini')?.value || 0);
    const n   = parseInt(document.getElementById('msim-n')?.value || 3);
    const total = _modalSit.total;
    const col = _modalSit.colegiado;

    // Inicial de monto LIBRE (decisión Duilio): el 20% es SOLO SUGERENCIA, NUNCA bloquea.
    if (ini < Math.ceil(total * 0.20)) {
        toast(`Inicial bajo el sugerido (20% = ${_soles(Math.ceil(total * 0.20))}) — se registra igual`, 'warn');
    }

    _ensureFraccParams();
    const CUOTA_MIN = ((_fraccParams || {}).cuota_minima != null) ? Number(_fraccParams.cuota_minima) : 100;
    const _rep = _repartoEntero(total - ini, n);
    const cuota = _rep.regular;
    if (cuota < CUOTA_MIN) {
        toast(_txtAvisoCuotaMin(total - ini, CUOTA_MIN, _maxCuotasParam()), 'err'); return;
    }

    // Calcular fechas de vencimiento
    const hoy = new Date();
    const meses = ['Ene','Feb','Mar','Abr','May','Jun','Jul','Ago','Sep','Oct','Nov','Dic'];
    const cuotas = [];
    for (let i = 1; i <= n; i++) {
        const d = new Date(hoy.getFullYear(), hoy.getMonth() + i, _diaVencFracc());
        cuotas.push(`${meses[d.getMonth()]} ${d.getFullYear()}: ${_soles(_rep.montos[i - 1])}`);
    }

    // Añadir al carrito como un ítem especial de fraccionamiento
    // Verificar si ya hay una cuota inicial en el carrito
    const existeFracc = carrito.some(i => i.tipo === 'fraccionamiento');
    if (existeFracc) {
        toast('Ya hay una cuota inicial en el carrito', 'warn'); return;
    }

    carrito.push({
        tipo: 'fraccionamiento',
        concepto_id: null,
        descripcion: `Fraccionamiento — Cuota Inicial (${_txtCuotas(_rep)})`,
        monto: ini,
        _fracc_meta: {
            colegiado_id: col.id,
            cuota_ini: ini,
            n_cuotas: n,
            monto_cuota: cuota,
            total: total,
            cronograma: cuotas
        }
    });

    renderCarrito();
    toast(`Cuota inicial S/ ${ini.toFixed(2)} agregada · ${_txtCuotas(_rep)}`, 'ok');
    cerrarModalInhabil();

    // Mostrar resumen del plan en el carrito
    setTimeout(() => _mostrarResumenFraccEnCarrito(ini, n, cuota, cuotas), 300);
}

function _mostrarResumenFraccEnCarrito(ini, n, cuota, cronograma) {
    // Agregar un bloque informativo debajo del carrito
    const cartBody = document.getElementById('cartBody');
    if (!cartBody) return;

    const existing = document.getElementById('fracc-resumen-carrito');
    if (existing) existing.remove();

    const div = document.createElement('div');
    div.id = 'fracc-resumen-carrito';
    div.style.cssText = `
        margin:8px 12px;padding:12px;
        background:rgba(124,58,237,.06);
        border:1px solid rgba(124,58,237,.15);
        border-radius:10px;font-size:11px;
    `;
    div.innerHTML = `
        <div style="font-weight:700;color:#8b5cf6;margin-bottom:8px">
            📅 Plan de cuotas restantes
        </div>
        ${cronograma.map((c,i) => `
        <div style="display:flex;justify-content:space-between;padding:4px 0;
                    border-bottom:1px solid rgba(255,255,255,.04);color:#94a3b8">
            <span>Cuota ${i+1}</span>
            <span style="font-weight:600;color:#e2e8f0">${c}</span>
        </div>`).join('')}
        <div style="margin-top:8px;font-size:10px;color:#4ade80">
            ✓ Al cobrar la inicial → habilidad inmediata
        </div>
    `;
    cartBody.appendChild(div);
}

// Limpiar resumen fraccionamiento cuando se limpia el carrito
const _renderCarritoOrig = window.renderCarrito;
window.renderCarrito = function() {
    _renderCarritoOrig();
    // Si no hay fraccionamiento en carrito, quitar resumen
    if (!carrito.some(i => i.tipo === 'fraccionamiento')) {
        const r = document.getElementById('fracc-resumen-carrito');
        if (r) r.remove();
    }
};


// ======================
/* GENERADOR DE DEUDAS */
// ======================
// ── GENERADOR DE DEUDAS ──────────────────────────────────────

async function cargarResumenFraccionamientos() {
    try {
        const r = await fetch('/api/finanzas/fraccionamientos/resumen');
        const d = await r.json();
 
        const cnt = document.getElementById('cntGenerador');
        if (cnt) {
            cnt.textContent = d.en_riesgo > 0 ? d.en_riesgo : '';
            cnt.style.display = d.en_riesgo > 0 ? 'inline' : 'none';
        }
 
        const res = document.getElementById('fraccResumen');
        if (res) res.innerHTML = `
            <div style="display:grid;grid-template-columns:repeat(3,1fr);gap:8px;">
                <div style="text-align:center;background:rgba(0,0,0,.2);border-radius:6px;padding:8px;">
                    <div style="font-size:18px;font-weight:700;color:#f59e0b">${d.total_activos}</div>
                    <div style="font-size:10px;color:#888">Activos</div>
                </div>
                <div style="text-align:center;background:rgba(0,0,0,.2);border-radius:6px;padding:8px;">
                    <div style="font-size:18px;font-weight:700;color:#ef4444">${d.en_riesgo}</div>
                    <div style="font-size:10px;color:#888">En riesgo</div>
                </div>
                <div style="text-align:center;background:rgba(0,0,0,.2);border-radius:6px;padding:8px;">
                    <div style="font-size:18px;font-weight:700;color:#ef4444">S/ ${d.total_monto_vencido.toFixed(2)}</div>
                    <div style="font-size:10px;color:#888">Monto vencido</div>
                </div>
            </div>`;
 
        const det = document.getElementById('fraccDetalle');
        if (det) {
            if (d.detalle_riesgo?.length) {
                det.innerHTML = d.detalle_riesgo.map(f => `
                    <div style="display:flex;justify-content:space-between;align-items:center;
                                background:rgba(239,68,68,.07);border:1px solid rgba(239,68,68,.2);
                                border-radius:6px;padding:8px 10px;font-size:12px;">
                        <div>
                            <span style="font-weight:600;color:#eee">${f.colegiado}</span>
                            <span style="color:#888;margin-left:6px">${f.nombre}</span>
                        </div>
                        <div style="text-align:right;">
                            <div style="color:#ef4444;font-weight:600">${f.cuotas_vencidas} cuota${f.cuotas_vencidas>1?'s':''} vencida${f.cuotas_vencidas>1?'s':''}</div>
                            <div style="color:#888;font-size:10px">S/ ${f.monto_vencido.toFixed(2)} · ${f.consecutivas} consec.</div>
                        </div>
                    </div>`).join('');
            } else {
                det.innerHTML = '<div style="color:#22c55e;font-size:12px;text-align:center;padding:8px;">✅ Sin fraccionamientos en riesgo</div>';
            }
 
            // Padrón de exclusiones
            const rp = await fetch('/api/finanzas/generador/resumen-padron');
            const dp = await rp.json();
            const excluidos = dp.padron.filter(r =>
                ['fallecido','vitalicio','retirado','suspendido','baja','candidato_retiro'].includes(r.condicion)
            );
            const totalExcluidos = excluidos.reduce((s,r) => s+r.total, 0);
            if (excluidos.length) {
                det.innerHTML += `
                    <div style="margin-top:10px;padding:8px;background:rgba(0,0,0,.2);border-radius:8px;font-size:11px;">
                        <div style="color:#888;margin-bottom:6px;text-transform:uppercase;letter-spacing:.05em;">
                            Exclusiones del generador (${totalExcluidos})
                        </div>
                        ${excluidos.map(r => `
                            <div style="display:flex;justify-content:space-between;padding:2px 0;">
                                <span style="color:#aaa;text-transform:capitalize">${r.condicion}</span>
                                <span style="color:#eee;font-weight:600">${r.total}</span>
                            </div>`).join('')}
                        ${dp.alerta_retiro ? `<div style="color:#f59e0b;margin-top:6px;font-size:10px;">
                            ⚠ ${dp.candidatos_retiro} candidato${dp.candidatos_retiro>1?'s':''} a retiro — revisar con el Colegio
                        </div>` : ''}
                    </div>`;
            }
        }
    } catch(e) {
        console.error('[Generador]', e);
    }
}


// Tanda 52: años libres en el Generador (el servidor decide si se puede y avisa si el año es lejano).
function genPoblarAnios() {
    const sel = document.getElementById('genAnio');
    if (!sel || sel.dataset.t52) return;
    const ah = new Date();
    ah.setMinutes(ah.getMinutes() + ah.getTimezoneOffset() - 300);   // hora de Lima
    const act = ah.getFullYear();
    const previo = parseInt(sel.value, 10) || act;
    let html = '';
    for (let a = act + 10; a >= 2015; a--) html += `<option value="${a}"${a === previo ? ' selected' : ''}>${a}</option>`;
    sel.innerHTML = html;
    sel.dataset.t52 = '1';
}

async function consultarEstadoMes() {
    const mes  = document.getElementById('genMes').value;
    const anio = document.getElementById('genAnio').value;
    const estadoDiv  = document.getElementById('genEstadoMes');
    const btnGen     = document.getElementById('btnGenerar');
    const btnRev     = document.getElementById('btnRevertir');
    const resultado  = document.getElementById('genOrdResultado');
    const rollback   = document.getElementById('rollbackPanel');
 
    // Resetear
    resultado.innerHTML = '';
    rollback.style.display = 'none';
 
    if (!mes) {
        estadoDiv.style.display = 'none';
        btnGen.disabled = true; btnGen.style.opacity = '.4'; btnGen.style.cursor = 'not-allowed';
        btnRev.disabled = true; btnRev.style.opacity = '.4'; btnRev.style.cursor = 'not-allowed';
        return;
    }
 
    estadoDiv.style.display = 'block';
    document.getElementById('genEstadoIndicador').innerHTML = '⏳ Consultando...';
    document.getElementById('genLotesLista').innerHTML = '';
 
    try {
        const r = await fetch(`/api/finanzas/generador/estado-mes?anio=${anio}&mes=${mes}`);
        const d = await r.json();
 
        const ind = document.getElementById('genEstadoIndicador');
        const lista = document.getElementById('genLotesLista');
 
        // Tanda 52: año posterior con la regla por vencimiento apagada → no se genera y se explica (no es un error).
        if (d.bloqueado) {
            ind.style.background = 'rgba(245,158,11,.08)';
            ind.style.border = '1px solid rgba(245,158,11,.3)';
            ind.innerHTML = `<span style="color:#f59e0b">ℹ ${d.mensaje || 'No se puede generar este mes.'}</span>`;
            lista.innerHTML = '';
            btnGen.disabled = true;  btnGen.style.opacity = '.4'; btnGen.style.cursor = 'not-allowed';
            btnRev.disabled = true;  btnRev.style.opacity = '.4'; btnRev.style.cursor = 'not-allowed';
            return;
        }
        const genExtra = (d.aviso ? `<div style="color:#f59e0b;margin-top:4px">⚠ ${d.aviso}</div>` : '')
            + (d.existentes ? `<div style="color:#94a3b8;margin-top:4px">Ya existen ${d.existentes} cuota(s) de este mes (Generador, Pronto Pago, Caja o Excel): a esos colegiados no se les vuelve a crear.</div>` : '');
 
        if (!d.generado) {
            ind.style.background = 'rgba(129,140,248,.1)';
            ind.style.border = '1px solid rgba(129,140,248,.2)';
            ind.innerHTML = `<span style="color:#818cf8">⭕ Sin deudas generadas para ${d.periodo}</span>` + genExtra;
            lista.innerHTML = '';
 
            // Habilitar solo Generar
            btnGen.disabled = false; btnGen.style.opacity = '1'; btnGen.style.cursor = 'pointer';
            btnRev.disabled = true;  btnRev.style.opacity = '.4'; btnRev.style.cursor = 'not-allowed';
        } else {
            ind.style.background = 'rgba(34,197,94,.08)';
            ind.style.border = '1px solid rgba(34,197,94,.2)';
            ind.innerHTML = `<span style="color:#22c55e">✅ Generado — ${d.periodo}</span>` + genExtra;
 
            lista.innerHTML = d.lotes.map(l => `
                <div style="background:rgba(0,0,0,.2);border-radius:8px;padding:8px 10px;font-size:11px;">
                    <div style="display:flex;justify-content:space-between;align-items:center;">
                        <span style="color:#818cf8;font-family:monospace">${l.lote_id}</span>
                        <span style="color:#888">${l.fecha}</span>
                    </div>
                    <div style="display:flex;gap:12px;margin-top:4px;">
                        <span style="color:#eee">Total: <strong>${l.total}</strong></span>
                        <span style="color:#f59e0b">Pendientes: <strong>${l.pendientes}</strong></span>
                        <span style="color:#22c55e">Con pagos: <strong>${l.con_pagos}</strong></span>
                    </div>
                </div>`).join('');
 
            // Deshabilitar Generar (ya existe), habilitar Revertir solo si hay pendientes
            btnGen.disabled = true;  btnGen.style.opacity = '.4'; btnGen.style.cursor = 'not-allowed';
            const hayReversibles = d.lotes.some(l => l.reversible);
            btnRev.disabled = !hayReversibles;
            btnRev.style.opacity = hayReversibles ? '1' : '.4';
            btnRev.style.cursor  = hayReversibles ? 'pointer' : 'not-allowed';
        }
    } catch(e) {
        document.getElementById('genEstadoIndicador').innerHTML = '<span style="color:#ef4444">❌ Error al consultar</span>';
    }
}
 
function mostrarPanelRevertir() {
    const mes  = document.getElementById('genMes').value;
    const anio = document.getElementById('genAnio').value;
 
    // Pre-llenar con los lotes reversibles del mes
    fetch(`/api/finanzas/generador/estado-mes?anio=${anio}&mes=${mes}`)
        .then(r => r.json())
        .then(d => {
            const reversibles = d.lotes.filter(l => l.reversible);
            const opciones = document.getElementById('rollbackLotesOpciones');
            opciones.innerHTML = reversibles.map((l,i) => `
                <label style="display:flex;align-items:center;gap:8px;padding:6px 8px;
                              background:rgba(0,0,0,.2);border-radius:6px;cursor:pointer;
                              font-size:12px;margin-bottom:4px;">
                    <input type="radio" name="loteRevertir" value="${l.lote_id}"
                           ${i===0?'checked':''}
                           onchange="document.getElementById('rollbackLoteId').value=this.value">
                    <span style="color:#818cf8;font-family:monospace">${l.lote_id}</span>
                    <span style="color:#f59e0b;margin-left:auto">${l.pendientes} reversibles</span>
                </label>`).join('');
 
            if (reversibles.length > 0) {
                document.getElementById('rollbackLoteId').value = reversibles[0].lote_id;
            }
 
            document.getElementById('rollbackPanel').style.display = 'block';
            document.getElementById('rollbackResultado').innerHTML = '';
            document.getElementById('rollbackMotivo').value = '';
        });
}
 
async function generarCuotasOrdinarias() {
    const mes  = parseInt(document.getElementById('genMes').value);
    const anio = parseInt(document.getElementById('genAnio').value);
    if (!mes) return;
 
    const el  = document.getElementById('genOrdResultado');
    const btn = document.getElementById('btnGenerar');
    el.innerHTML = '⏳ Generando...';
    btn.disabled = true;
 
    try {
        const r = await fetch('/api/finanzas/generador/cuotas-ordinarias', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({anio, mes}),
        });
        const d = await r.json();
        if (d.ok) {
            el.innerHTML = `<span style="color:#22c55e">✅ Lote: <strong>${d.lote_id}</strong> — Generadas: <strong>${d.generadas}</strong> · Omitidas: ${d.omitidas} · Errores: ${d.errores}</span>`
                + (d.duplicados_evitados ? `<div style="color:#94a3b8">${d.duplicados_evitados} no se crearon porque ese colegiado ya tenía el mes (o el año) registrado de otra forma.</div>` : '')
                + (d.aviso ? `<div style="color:#f59e0b">⚠ ${d.aviso}</div>` : '');
            setTimeout(() => consultarEstadoMes(), 1000);
        } else if (d.bloqueado) {
            // Tanda 52: no es un error — se explica por qué no se generó.
            el.innerHTML = `<span style="color:#f59e0b">ℹ ${d.mensaje}</span>`;
        } else {
            el.innerHTML = `<span style="color:#ef4444">❌ ${d.error || 'Error'}</span>`;
            btn.disabled = false; btn.style.opacity='1'; btn.style.cursor='pointer';
        }
    } catch(e) {
        el.innerHTML = `<span style="color:#ef4444">❌ Error de conexión</span>`;
        btn.disabled = false; btn.style.opacity='1'; btn.style.cursor='pointer';
    }
}
 
async function ejecutarRollback() {
    const lote_id = document.getElementById('rollbackLoteId').value.trim();
    const motivo  = document.getElementById('rollbackMotivo').value.trim();
    const el      = document.getElementById('rollbackResultado');
 
    if (!lote_id) { el.innerHTML = '<span style="color:#ef4444">⚠ Selecciona un lote</span>'; return; }
    if (!motivo)  { el.innerHTML = '<span style="color:#ef4444">⚠ El motivo es obligatorio</span>'; return; }
 
    el.innerHTML = '⏳ Revirtiendo...';
 
    try {
        const r = await fetch('/api/finanzas/generador/rollback', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({lote_id, motivo}),
        });
        const d = await r.json();
        if (d.ok) {
            el.innerHTML = `<span style="color:#22c55e">✅ ${d.mensaje}</span>`;
            setTimeout(() => {
                document.getElementById('rollbackPanel').style.display = 'none';
                consultarEstadoMes();
            }, 2000);
        } else {
            el.innerHTML = `<span style="color:#ef4444">❌ ${d.error || 'Error'}</span>`;
        }
    } catch(e) {
        el.innerHTML = `<span style="color:#ef4444">❌ Error de conexión</span>`;
    }
}
 
async function generarCuotasFraccionamiento() {
    const el = document.getElementById('genFraccResultado');
    el.innerHTML = '⏳ Generando...';
    try {
        const r = await fetch('/api/finanzas/generador/cuotas-fraccionamiento', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({}),
        });
        const d = await r.json();
        if (d.ok) {
            const alertas = d.alertas?.length
                ? `<br><span style="color:#f59e0b">⚠ ${d.alertas.length} fraccionamiento(s) en riesgo</span>` : '';
            el.innerHTML = `<span style="color:#22c55e">✅ Lote: <strong>${d.lote_id}</strong> — Generadas: <strong>${d.generadas}</strong> · Omitidas: ${d.omitidas}${alertas}</span>`;
            cargarResumenFraccionamientos();
        } else {
            el.innerHTML = `<span style="color:#ef4444">❌ ${d.error || 'Error'}</span>`;
        }
    } catch(e) {
        el.innerHTML = `<span style="color:#ef4444">❌ Error de conexión</span>`;
    }
}

function mostrarRollback() {
    document.getElementById('rollbackPanel').style.display = 'block';
}

async function ejecutarRollback() {
    const lote_id = document.getElementById('rollbackLoteId').value.trim();
    const motivo  = document.getElementById('rollbackMotivo').value.trim();
    const el      = document.getElementById('rollbackResultado');
    if (!lote_id || !motivo) {
        el.innerHTML = '<span style="color:#ef4444">⚠ Lote ID y motivo son obligatorios</span>';
        return;
    }
    el.innerHTML = '⏳ Revirtiendo...';
    try {
        const r = await fetch('/api/finanzas/generador/rollback', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({lote_id, motivo}),
        });
        const d = await r.json();
        if (d.ok) {
            el.innerHTML = `<span style="color:#22c55e">✅ ${d.mensaje}</span>`;

            document.getElementById('rollbackLoteId').value = '';
            document.getElementById('rollbackMotivo').value = '';
            document.querySelector('[onclick="ejecutarRollback()"]').disabled = true;
            setTimeout(() => document.getElementById('rollbackPanel').style.display = 'none', 3000);

        } else {
            el.innerHTML = `<span style="color:#ef4444">❌ ${d.error || 'Error'}</span>`;
        }
    } catch(e) {
        el.innerHTML = `<span style="color:#ef4444">❌ Error de conexión</span>`;
    }
}

/* ══════════════════════════════════════════════════════════════════
   zClaude-77 — Selector "Crear fraccionamiento" (FRACCIONAR LO SELECCIONADO)
   ══════════════════════════════════════════════════════════════════ */

const _tabModalZ77Prev = window._tabModal;
window._tabModal = function(tab) {
    _tabModalZ77Prev(tab);
    if (tab === 'fracc' && _modalSit) {
        setTimeout(() => _renderFraccSelector(_modalSit.deudas || []), 120);
    }
};

function _fNum(v) { return (Math.round((+v || 0) * 100) / 100); }

/* Tanda 8 — planes NUEVOS sin céntimos (mismo cálculo que app/utils/cuotas_enteras.py):
   n-1 cuotas en soles enteros redondeando hacia abajo; la última absorbe la diferencia.
   S/ 874 en 8 → 7 de S/ 109 y la última de S/ 111. La inicial sugerida = ceil(deuda × 0.20). */
function _repartoEntero(saldo, n) {
    n = parseInt(n, 10) || 0;
    if (n <= 0) return { regular: 0, ultima: 0, montos: [] };
    const sal = _fNum(saldo);
    const regular = Math.floor(sal / n + 1e-9);
    const ultima = _fNum(sal - regular * (n - 1));
    const montos = Array.from({ length: n }, (_, i) => (i === n - 1 ? ultima : regular));
    return { regular, ultima, montos };
}
/* Tanda 9 — día de vencimiento de las cuotas desde Parámetros (planes nuevos; fallback 15). */
function _diaVencFracc() { const d = Number((_fraccParams || {}).dia_vencimiento); return (d >= 1 && d <= 28) ? d : 15; }
function _soles(x) { const v = _fNum(x); return 'S/ ' + (Number.isInteger(v) ? v.toFixed(0) : v.toFixed(2)); }
function _txtCuotas(r) {
    const n = r.montos.length;
    if (!n) return '';
    if (n === 1 || r.ultima === r.regular) return `${n} cuota${n > 1 ? 's' : ''} de ${_soles(r.regular)}`;
    return `${n - 1} cuota${n > 2 ? 's' : ''} de ${_soles(r.regular)} y la última de ${_soles(r.ultima)}`;
}
/* Tanda 12 — línea de cuadre: "Inicial S/ 52 + cuotas S/ 208 = Total S/ 260". */
function _txtCuadre(inicial, r) {
    const c = _fNum(r.montos.reduce((a, b) => a + b, 0));
    const ini = _fNum(inicial);
    return `Inicial ${_soles(ini)} + cuotas ${_soles(c)} = Total ${_soles(_fNum(ini + c))}`;
}
/* Tanda 12 — aviso de cuota mínima en términos simples (evalúa la cuota REGULAR, la más baja). */
function _maxCuotasPorMinimo(saldo, cuotaMin, maxCuotas) {
    const m = Math.ceil(+cuotaMin || 0);
    if (m <= 0) return maxCuotas;
    return Math.min(maxCuotas, Math.floor(_fNum(saldo) / m + 1e-9));
}
function _txtAvisoCuotaMin(saldo, cuotaMin, maxCuotas) {
    const k = _maxCuotasPorMinimo(saldo, cuotaMin, maxCuotas);
    return k >= 2
        ? `Con la cuota mínima de ${_soles(cuotaMin)}, esta deuda admite hasta ${k} cuotas.`
        : `Con la cuota mínima de ${_soles(cuotaMin)}, esta deuda no alcanza para 2 cuotas: baje la inicial o elija más deuda.`;
}
function _maxCuotasParam() { const v = Number((_fraccParams || {}).max_cuotas); return v > 0 ? v : 12; }
/* Tanda 13 — línea de pérdida de las «Condiciones del plan»: solo si la pérdida está encendida
   (parámetro perdida_habilitada) y con el número de cuotas del preset de Condiciones. */
function _lineaPerdidaPlan() {
    const P = _fraccParams || {};
    if (P.perdida_habilitada !== true) return '';
    const n = parseInt(P.perdida_cuotas_consecutivas, 10);
    if (!(n > 0)) return '';
    return `${n} cuota${n > 1 ? 's' : ''} impaga${n > 1 ? 's' : ''} consecutiva${n > 1 ? 's' : ''}: pérdida del plan`;
}
function _htmlLineaPerdida() {
    const t = _lineaPerdidaPlan();
    return t ? `<div style="display:flex;align-items:flex-start;gap:8px;margin-bottom:6px;font-size:11px;color:#94a3b8">
                    <span>⚠️</span><span>${t}</span></div>` : '';
}
function _pintarLineaPerdida() { const el = document.getElementById('cond-linea-perdida'); if (el) el.innerHTML = _htmlLineaPerdida(); }
/* Bloque de plan para los simuladores: texto de cuotas + cuadre. */
function _bloquePlanTxt(inicial, r) {
    return `<div style="margin-top:8px;font-size:12px;font-weight:700;color:#e2e8f0;text-align:center">${_txtCuotas(r)}</div>
            <div style="font-size:11px;color:#94a3b8;text-align:center">${_txtCuadre(inicial, r)}</div>`;
}

/* Tanda 26 — reglas del fraccionamiento desde Parámetros (nada fijo en la pantalla) */
function _t26Bloquea() { return FraccReglas.bloquea(_fraccParams || {}); }   // tanda 28: componente común
function _t26Pct() { return FraccReglas.pct(_fraccParams || {}); }
function _t26MinCuotas() { return FraccReglas.minCuotas(_fraccParams || {}); }
function _t26TxtInicial() { return FraccReglas.txtInicial(_fraccParams || {}) + ':'; }
function _t26NoIncluye(lista) {
    return FraccReglas.htmlNoIncluye(lista, _esc, _soles);   // tanda 28: componente común
}
function _t26NoIncluyeAnterior(lista) {   // tanda 28: ya no se usa (queda por referencia)
    if (!lista || !lista.length) return '';
    return `<div style="margin-top:10px;padding:10px 12px;border:1px dashed rgba(249,198,74,.35);border-radius:10px;
                        background:rgba(249,198,74,.05);font-size:11px;color:#f9c64a">
                <div style="font-weight:700;margin-bottom:4px">No incluye:</div>
                ${lista.map(d => `<div>• ${_esc(d.concept || 'Deuda')} — ${_soles(+d.balance || 0)} (${_esc(d.motivo_no_fraccionable || 'no fraccionable')})</div>`).join('')}
            </div>`;
}

function _renderFraccSelector(deudas) {
    const wrap = document.getElementById('frac-selector-wrap');
    if (!wrap) return;

    const _conSaldo = (deudas || []).filter(d => (+d.balance || 0) > 0);
    const noFracc  = _conSaldo.filter(d => d.fraccionable === false);   // tanda 26: «No incluye»
    const todas    = _conSaldo.filter(d => d.fraccionable !== false);
    const visibles = todas.filter(d => d.mostrar !== false);
    const futuras  = todas.filter(d => d.categoria === 'ordinaria_actual_futura');

    if (visibles.length === 0) {
        wrap.innerHTML = `
            <div style="background:rgba(99,102,241,.04);border:1px solid rgba(99,102,241,.12);
                        border-radius:12px;padding:14px;text-align:center;color:#64748b;font-size:12px">
                Sin deudas elegibles para fraccionar.
            </div>${_t26NoIncluye(noFracc)}`;
        return;
    }

    const fila = (d) => {
        // Tanda 13: arrancan TODAS marcadas (también las cuotas posteriores del año), para que el total
        // coincida con el del simulador. La cajera desmarca las que no quiera (las obligatorias no).
        const checked  = d.marcada === false ? '' : 'checked';   // tanda 26: «opcional» arranca desmarcada (Parámetros)
        const disabled = d.bloqueada      ? 'disabled' : '';
        const badgeOblig = d.bloqueada
            ? '<span style="background:#1e3a5f;color:#8ab4f8;padding:1px 6px;border-radius:4px;font-size:9px;margin-left:6px;font-weight:700;letter-spacing:.3px">OBLIGATORIA</span>'
            : '';
        const badgeMes = d.categoria === 'ordinaria_actual_mes_en_curso'
            ? '<span style="background:#4a3a1e;color:#f9c64a;padding:1px 6px;border-radius:4px;font-size:9px;margin-left:6px;font-weight:700;letter-spacing:.3px">MES ACTUAL</span>'
            : '';
        return `
        <label class="frac-fila" data-debt-id="${d.id}"
            style="display:flex;align-items:center;gap:10px;padding:8px 10px;
                   border-top:1px solid rgba(255,255,255,.04);cursor:${d.bloqueada?'not-allowed':'pointer'};
                   opacity:${d.bloqueada?'.85':'1'}">
            <input type="checkbox" class="frac-check"
                   value="${d.id}" ${checked} ${disabled}
                   data-balance="${(+d.balance||0).toFixed(2)}"
                   style="width:16px;height:16px;cursor:${d.bloqueada?'not-allowed':'pointer'};accent-color:#818cf8">
            <div style="flex:1;min-width:0">
                <div style="font-size:12px;font-weight:600;color:#e2e8f0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">
                    ${d.concept || d.concepto || 'Cuota'} ${badgeOblig} ${badgeMes}
                </div>
                <div style="font-size:10px;color:#64748b">${d.period_label || d.periodo || ''}</div>
            </div>
            <div style="font-size:13px;font-weight:700;color:#fca5a5">
                S/ ${(+d.balance||0).toFixed(2)}
            </div>
        </label>`;
    };

    const collapsable = futuras.length > 0 ? `
        <details class="frac-cuotas-futuras"
            style="margin:10px 0;padding:0;border:1px dashed rgba(255,255,255,.12);border-radius:8px;background:rgba(0,0,0,.15)">
            <summary style="padding:8px 12px;cursor:pointer;font-size:11px;font-weight:600;color:#94a3b8;list-style:none">
                ▶ Cuotas posteriores del año
                (<span>${futuras.length}</span>, incluidas en el total · se pueden desmarcar)
            </summary>
            <div style="border-top:1px solid rgba(255,255,255,.06)">
                ${futuras.map(fila).join('')}
            </div>
        </details>` : '';

    wrap.innerHTML = `
        <div style="background:rgba(124,58,237,.05);border:1px solid rgba(124,58,237,.18);
                    border-radius:12px;padding:14px">
            <div style="display:flex;align-items:center;gap:8px;margin-bottom:6px">
                <span style="font-size:13px;font-weight:800;color:#a78bfa">📋 Crear fraccionamiento</span>
            </div>
            <!-- Tanda 14: condiciones vigentes (desde Parámetros, vía servidor) -->
            <div id="frac-condiciones"></div>
            <div style="font-size:10px;color:#64748b;margin-bottom:10px">
                <!-- Tanda 26: todas las deudas pendientes vienen marcadas -->
                <strong style="color:#e2e8f0">${FraccReglas.TEXTO_TODAS}</strong>
                ${todas.some(d => d.bloqueada) ? '<br>Las marcadas <strong style="color:#8ab4f8">OBLIGATORIAS</strong> no se pueden quitar.' : ''}
            </div>

            <div style="background:#0a0d16;border:1px solid rgba(255,255,255,.05);
                        border-radius:10px;overflow:hidden">
                ${visibles.filter(d => d.categoria !== 'ordinaria_actual_futura').map(fila).join('')}
            </div>

            ${collapsable}

            ${_t26NoIncluye(noFracc)}

            <div style="background:#0a0d16;border-radius:10px;padding:12px;margin-top:10px;
                        border:1px solid rgba(124,58,237,.18);display:grid;gap:8px">
                <div style="display:flex;justify-content:space-between;align-items:center;font-size:12px">
                    <span style="color:#94a3b8">Seleccionado:</span>
                    <strong id="frac-total-seleccionado" style="color:#e2e8f0;font-size:14px">S/ 0.00</strong>
                </div>
                <div style="display:flex;justify-content:space-between;align-items:center;font-size:12px">
                    <span id="frac-inicial-lbl" style="color:#94a3b8">${_t26TxtInicial()}</span>
                    <strong id="frac-inicial-minimo" style="color:#94a3b8">S/ 0.00</strong>
                </div>
                <div style="display:grid;grid-template-columns:1fr auto;gap:10px;align-items:center;font-size:12px">
                    <label for="frac-inicial-actual" style="color:#94a3b8">Inicial a cobrar:</label>
                    <input type="number" id="frac-inicial-actual" step="0.10" min="0"
                        style="width:120px;padding:6px 10px;background:#1e2535;
                               border:1px solid rgba(124,58,237,.3);border-radius:8px;
                               color:#fff;font-size:13px;font-weight:700;font-family:inherit;text-align:right">
                </div>
                <div style="display:flex;justify-content:space-between;align-items:center;font-size:12px">
                    <span style="color:#94a3b8">Saldo a fraccionar:</span>
                    <strong id="frac-saldo-fraccionar" style="color:#e2e8f0">S/ 0.00</strong>
                </div>
                <div style="display:grid;grid-template-columns:1fr auto;gap:10px;align-items:center;font-size:12px">
                    <label for="frac-num-cuotas" style="color:#94a3b8">N° de cuotas:</label>
                    <input type="number" id="frac-num-cuotas" min="${_t26MinCuotas()}" max="${_fraccMaxCuotas()}" value="6"
                        style="width:70px;padding:6px 10px;background:#1e2535;
                               border:1px solid rgba(124,58,237,.3);border-radius:8px;
                               color:#fff;font-size:13px;font-weight:700;font-family:inherit;text-align:right">
                </div>
                <div id="frac-mensaje" style="font-size:11px;margin-top:2px"></div>
            </div>

            <button id="btn-fraccionar-seleccionado" disabled
                onclick="_fraccionarSeleccionado()"
                style="margin-top:10px;width:100%;padding:13px;border:none;border-radius:12px;
                       font-size:13px;font-weight:800;cursor:pointer;
                       background:linear-gradient(135deg,#7c3aed,#8b5cf6);color:#fff;
                       font-family:inherit;letter-spacing:.5px">
                FRACCIONAR LO SELECCIONADO
            </button>
        </div>
    `;

    wrap.querySelectorAll('.frac-check').forEach(c => {
        c.addEventListener('change', _recalcFraccSel);
    });
    const inpIni = document.getElementById('frac-inicial-actual');
    inpIni.addEventListener('input', e => {
        e.target.dataset.touched = 'true';
        _recalcFraccSel();
    });
    document.getElementById('frac-num-cuotas').addEventListener('input', _recalcFraccSel);
    if (typeof CondicionesFracc !== 'undefined') CondicionesFracc.pintar('frac-condiciones');   // tanda 14

    _recalcFraccSel();
}

// Pisos de fraccionamiento desde parametros_sistema (fuente única). Se cargan 1 vez
// y se cachean; FALLBACK a los literales históricos si el endpoint no responde.
let _fraccParams = null;
let _fraccParamsLoading = false;
function _ensureFraccParams() {
    if (_fraccParams !== null || _fraccParamsLoading) return;
    _fraccParamsLoading = true;
    fetch('/api/admin/parametros/fraccionamiento?solo_valores=1', { credentials: 'same-origin' })
        .then(r => r.ok ? r.json() : Promise.reject(r.status))
        .then(d => { _fraccParams = d || {}; })
        .catch(() => { _fraccParams = {}; })   // fallback: se usarán los literales
        .finally(() => {
            _fraccParamsLoading = false;
            try { _recalcFraccSel(); } catch (e) {}   // re-render con los valores ya cargados
            try { _pintarLineaPerdida(); } catch (e) {}   // tanda 13: línea de pérdida de las condiciones
            // Re-render de los simuladores con los parámetros ya cargados (selects + cálculo).
            try { _refreshFraccNumSelects(); } catch (e) {}
            try { const a = document.getElementById('sit-fracc-n'); if (a) a.dispatchEvent(new Event('change')); } catch (e) {}
            try { const b = document.getElementById('msim-n'); if (b) b.dispatchEvent(new Event('input')); } catch (e) {}
        });
}

// Opciones del <select> de cuotas: la lista EXISTENTE filtrada por max_cuotas de BD
// (no inventa opciones nuevas; solo recorta hacia abajo si el Colegio bajara el máximo).
function _fraccMaxCuotas() {
    const _P = _fraccParams || {};
    return (_P.max_cuotas != null) ? Number(_P.max_cuotas) : 12;
}
function _fraccNumOpts(label) {
    const mx = _fraccMaxCuotas();
    // Lista base + tramos largos; se recorta al max_cuotas de BD y siempre incluye el máximo.
    const _ops = [2, 3, 4, 6, 8, 10, 12, 15, 18, 20, 24, 30, 36, 48].filter(n => n <= mx);
    if (mx >= 2 && !_ops.includes(mx)) _ops.push(mx);
    return _ops
        .map(n => `<option value="${n}">${n} ${label}</option>`).join('');
}
function _refreshFraccNumSelects() {
    [['sit-fracc-n', 'cuotas'], ['msim-n', 'cuotas mensuales']].forEach(([id, label]) => {
        const sel = document.getElementById(id);
        if (!sel) return;
        const cur = sel.value;
        sel.innerHTML = _fraccNumOpts(label);
        if ([...sel.options].some(o => o.value === cur)) sel.value = cur;
    });
    // Label dinámico del máximo de cuotas (mismo max_cuotas de BD).
    const _lbl = document.getElementById('sit-fracc-maxlbl');
    if (_lbl) _lbl.textContent = _fraccMaxCuotas();
    const _inpN = document.getElementById('frac-num-cuotas');
    if (_inpN) _inpN.max = _fraccMaxCuotas();
}

function _recalcFraccSel() {
    const wrap = document.getElementById('frac-selector-wrap');
    if (!wrap) return;
    _ensureFraccParams();
    const checks = wrap.querySelectorAll('.frac-check:checked');
    let seleccionado = 0;
    checks.forEach(c => { seleccionado += parseFloat(c.dataset.balance || 0); });
    seleccionado = _fNum(seleccionado);

    // Pisos vigentes (tabla) con fallback a los literales. El 0.20 NO se toca (fórmula congelada).
    const _P = _fraccParams || {};
    const MONTO_MIN  = (_P.monto_minimo != null) ? Number(_P.monto_minimo) : 250;
    const CUOTA_MIN  = (_P.cuota_minima != null) ? Number(_P.cuota_minima) : 100;
    const MAX_CUOTAS = (_P.max_cuotas   != null) ? Number(_P.max_cuotas)   : 12;
    // Tanda 26: la inicial sale de Parámetros (% y piso absoluto); si inicial_minima_bloquea = sí, se rechaza.
    // Zona intocable 3: el literal 0.20 pasa al % del parámetro — AUTORIZADO por Duilio el 29-nov-2026 (hoy 20 → mismo resultado).
    const minimo = FraccReglas.inicialMinima(seleccionado, _P);   // tanda 28: componente común
    const inpIni = document.getElementById('frac-inicial-actual');
    let inicial = parseFloat(inpIni.value) || 0;

    if (inpIni.dataset.touched !== 'true') {
        inpIni.value = seleccionado > 0 ? String(minimo) : '';
        inicial = minimo;
    }

    const saldo = Math.max(0, _fNum(seleccionado - inicial));
    // Tanda 26: el selector de cuotas no pasa del máximo que permiten la cuota mínima y el máximo de cuotas.
    const _inpN = document.getElementById('frac-num-cuotas');
    FraccReglas.limitar(_inpN, saldo, _P);   // tanda 28: mismo límite que Secretaría (componente común)
    const _lbl = document.getElementById('frac-inicial-lbl'); if (_lbl) _lbl.textContent = _t26TxtInicial();
    const numCuotas = parseInt(_inpN.value, 10) || 0;
    const btn = document.getElementById('btn-fraccionar-seleccionado');
    const msg = document.getElementById('frac-mensaje');

    document.getElementById('frac-total-seleccionado').textContent = `S/ ${seleccionado.toFixed(2)}`;
    document.getElementById('frac-inicial-minimo').textContent     = _soles(minimo);
    document.getElementById('frac-saldo-fraccionar').textContent   = `S/ ${saldo.toFixed(2)}`;

    msg.textContent = ''; msg.style.color = '#94a3b8';
    const setErr  = (txt) => { msg.textContent = txt; msg.style.color = '#f87171'; btn.disabled = true; };
    const setWarn = (txt) => { msg.textContent = txt; msg.style.color = '#f9c64a'; btn.disabled = true; };

    if (seleccionado <= 0)               return setWarn('Selecciona al menos un concepto.');
    if (seleccionado < MONTO_MIN) {       // tanda 14: misma línea sencilla que «Condiciones vigentes»
        const _sol = (typeof CondicionesFracc !== 'undefined' && CondicionesFracc.soles) || (v => 'S/ ' + Number(v).toFixed(2));
        return setErr(`Fraccionamiento disponible desde ${_sol(MONTO_MIN)}; deuda seleccionada ${_sol(seleccionado)}.`);
    }
    let _warn20 = '';
    if (inicial + 0.009 < minimo) {
        if (_t26Bloquea()) return setErr(`La inicial no puede ser menor a la mínima: ${_soles(minimo)} (Parámetros).`);
        _warn20 = `⚠ Inicial bajo el sugerido (${_t26Pct()}% = ${_soles(minimo)}) — se registra igual. `;
    }
    if (inicial >= seleccionado)         return setWarn('El inicial cubre el total. Cobra directamente en lugar de fraccionar.');
    const _minN = _t26MinCuotas();   // tanda 26: 2, salvo que el Administrador fije un máximo de 1
    if (numCuotas < _minN || numCuotas > MAX_CUOTAS) return setErr(`El número de cuotas debe estar entre ${_minN} y ${MAX_CUOTAS}.`);

    const _rep = _repartoEntero(saldo, numCuotas);
    const mensual = _rep.regular;
    if (mensual < CUOTA_MIN) return setErr(_txtAvisoCuotaMin(saldo, CUOTA_MIN, MAX_CUOTAS) + ` Con ${numCuotas} cuotas, cada una sería de ${_soles(mensual)}.`);

    btn.disabled = false;
    msg.style.whiteSpace = 'pre-line';
    msg.textContent = _warn20 + `${_txtCuotas(_rep)}\n${_txtCuadre(inicial, _rep)}`;
    msg.style.color = _warn20 ? '#f9c64a' : '#4ade80';
}

/* ══════════════════════════════════════════════════════════════════
   zClaude-78 — Alta rápida de colegiado desde /caja
   ══════════════════════════════════════════════════════════════════ */
const AltaRapida = (() => {
  const $ = id => document.getElementById(id);

  async function abrir() {
    limpiar();
    const modal = $('modal-alta-rapida');
    if (!modal) return;
    modal.classList.add('is-open');
    await cargarInfo();
    $('alta-dni')?.focus();
  }

  function cerrar() {
    const modal = $('modal-alta-rapida');
    if (modal) modal.classList.remove('is-open');
  }

  async function cargarInfo() {
    const box = $('alta-info-box');
    if (!box) return;
    box.innerHTML = '<div class="alta-info-loading">Cargando información…</div>';
    try {
      const r = await fetch('/api/caja/colegiado/proxima-matricula');
      if (!r.ok) throw new Error('Error de servidor');
      const data = await r.json();

      let ultimoHtml;
      if (data.ultimo_registrado) {
        const u = data.ultimo_registrado;
        let fecha = '—';
        if (u.fecha_inscripcion) {
          try {
            fecha = new Date(u.fecha_inscripcion + 'T00:00:00').toLocaleDateString('es-PE', {
              day: '2-digit', month: '2-digit', year: 'numeric'
            });
          } catch (_) { fecha = u.fecha_inscripcion; }
        }
        const nombre = (u.nombre_completo || '').trim() || '—';
        ultimoHtml = `
          <span class="alta-info-label">Último registrado:</span>
          <span class="alta-info-value">${u.matricula} — ${nombre} (${fecha})</span>
        `;
      } else {
        ultimoHtml = `
          <span class="alta-info-label">Último registrado:</span>
          <span class="alta-info-value">—</span>
        `;
      }

      box.innerHTML = `
        <div class="alta-info-grid">
          <span class="alta-info-label">Próxima matrícula:</span>
          <span class="alta-info-value proxima">${data.proxima_matricula}</span>
          ${ultimoHtml}
          <span class="alta-info-note">
            Matrícula referencial. Se confirma al guardar.
          </span>
        </div>
      `;
    } catch (e) {
      box.innerHTML = `
        <div class="alta-info-error">
          No se pudo cargar la información de matrícula. Puedes continuar igual.
        </div>
      `;
    }
  }

  function limpiar() {
    ['alta-dni', 'alta-apenom', 'alta-whatsapp', 'alta-email', 'alta-fecha-fin-transeunte']
      .forEach(id => { const el = $(id); if (el) el.value = ''; });
    // zClaude-97f: reset checkbox + ocultar campo fecha
    const cb = $('alta-es-transeunte');
    if (cb) cb.checked = false;
    const wrap = $('alta-transeunte-fecha-wrap');
    if (wrap) wrap.style.display = 'none';
    mostrarMensaje('', '');
    validar();
  }

  function validar() {
    const dni      = $('alta-dni')?.value.trim() || '';
    const apenom   = $('alta-apenom')?.value.trim() || '';
    const whatsapp = $('alta-whatsapp')?.value.trim() || '';
    const email    = $('alta-email')?.value.trim() || '';

    const okDni  = /^\d{8}$/.test(dni);
    const okWha  = /^9\d{8}$/.test(whatsapp);
    const okMail = /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email);
    const okText = apenom.length >= 4 && /^[A-Za-zÁÉÍÓÚÑáéíóúñ\s\.\-,]+$/.test(apenom);

    const btn = $('btn-confirmar-alta');
    if (btn) btn.disabled = !(okDni && okWha && okMail && okText);
  }

  async function consultarReniec() {
    const dni = $('alta-dni')?.value.trim() || '';
    if (!/^\d{8}$/.test(dni)) {
      mostrarMensaje('DNI debe ser 8 dígitos', 'error');
      return;
    }
    mostrarMensaje('Consultando RENIEC…', 'info');
    try {
      const r = await fetch(`/api/publico/dni/${dni}`);
      const d = await r.json().catch(() => ({}));
      if (r.ok && d && d.ok && d.nombre) {
        $('alta-apenom').value = String(d.nombre).toUpperCase();
        mostrarMensaje('✓ Datos cargados. Verifica antes de guardar.', 'ok');
        validar();
      } else {
        mostrarMensaje('No se pudo consultar. Ingresa los datos manualmente.', 'warn');
      }
    } catch (e) {
      mostrarMensaje('Sin conexión con RENIEC. Ingresa los datos manualmente.', 'warn');
    }
  }

  async function confirmar() {
    // zClaude-97f: leer transeúnte
    const esTranseunte = !!($('alta-es-transeunte')?.checked);
    const fechaFin     = ($('alta-fecha-fin-transeunte')?.value || '').trim();
    const payload = {
      dni:               $('alta-dni').value.trim(),
      apellidos_nombres: $('alta-apenom').value.trim().toUpperCase(),
      telefono:          $('alta-whatsapp').value.trim(),
      email:             $('alta-email').value.trim().toLowerCase(),
      es_transeunte:     esTranseunte,
      fecha_fin_transeunte: (esTranseunte && fechaFin) ? fechaFin : null,
    };

    const btn = $('btn-confirmar-alta');
    if (btn) { btn.disabled = true; btn.textContent = 'Registrando…'; }
    mostrarMensaje('Registrando…', 'info');

    try {
      const r = await fetch('/api/caja/colegiado/alta-rapida', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      const data = await r.json().catch(() => ({}));

      if (r.status === 409) {
        const det = (data && data.detail) || {};
        const mat = det.codigo_matricula || '—';
        const nom = det.apellidos_nombres || '';
        cajaModal.confirmar(
          `El DNI ${payload.dni} ya está registrado con matrícula ${mat}\n` +
          `(${nom}).\n\nBúscalo directamente en el buscador.`,
          'Entendido',
          () => {}, false
        );
        if (btn) { btn.disabled = false; btn.textContent = 'Registrar y seleccionar'; }
        mostrarMensaje('DNI duplicado.', 'error');
        return;
      }

      if (!r.ok) {
        const detalle = (data && data.detail) || `HTTP ${r.status}`;
        const txt = Array.isArray(detalle)
          ? detalle.map(x => x.msg || JSON.stringify(x)).join('; ')
          : (typeof detalle === 'object' ? JSON.stringify(detalle) : detalle);
        mostrarMensaje(`Error: ${txt}`, 'error');
        if (btn) { btn.disabled = false; btn.textContent = 'Registrar y seleccionar'; }
        return;
      }

      // Éxito — cerrar modal y seleccionar al nuevo colegiado en /caja.
      cerrar();
      const colSel = {
        id: data.id,
        dni: data.dni,
        codigo_matricula: data.codigo_matricula,
        apellidos_nombres: data.apellidos_nombres,
        habilitado: !!data.habilitado,
        condicion: (data.condicion || 'habil'),   // NUEVO zClaude-97b
        // zClaude-97f
        es_transeunte: !!data.es_transeunte,
        fecha_fin_transeunte: data.fecha_fin_transeunte || null,
        total_deuda: 0,
      };
      if (typeof selCol === 'function') selCol(colSel);
      toast(`✓ Colegiado ${data.codigo_matricula} registrado. Procede al cobro.`, 'ok');
    } catch (e) {
      console.error('[zClaude-78] error:', e);
      mostrarMensaje('Error de conexión', 'error');
      if (btn) { btn.disabled = false; btn.textContent = 'Registrar y seleccionar'; }
    }
  }

  function mostrarMensaje(txt, tipo) {
    const el = $('alta-mensaje');
    if (!el) return;
    el.textContent = txt;
    el.className = 'alta-mensaje ' + (tipo || '');
  }

  function bind() {
    const btnAbrir = $('btn-alta-rapida');
    if (!btnAbrir) return; // no estamos en /caja
    btnAbrir.addEventListener('click', abrir);
    $('alta-btn-reniec')?.addEventListener('click', consultarReniec);
    $('btn-confirmar-alta')?.addEventListener('click', confirmar);
    // zClaude-97f: toggle visibilidad del campo fecha al marcar/desmarcar transeúnte
    $('alta-es-transeunte')?.addEventListener('change', (e) => {
      const wrap = $('alta-transeunte-fecha-wrap');
      if (wrap) wrap.style.display = e.target.checked ? 'block' : 'none';
      if (!e.target.checked) {
        const f = $('alta-fecha-fin-transeunte');
        if (f) f.value = '';
      }
    });
    document.querySelectorAll('[data-action="cerrar-alta"]')
      .forEach(b => b.addEventListener('click', cerrar));

    // Cierre con Escape
    document.addEventListener('keydown', e => {
      if (e.key === 'Escape') {
        const m = $('modal-alta-rapida');
        if (m && m.classList.contains('is-open')) cerrar();
      }
    });

    ['alta-dni', 'alta-apenom', 'alta-whatsapp', 'alta-email'].forEach(id => {
      $(id)?.addEventListener('input', validar);
    });

    // Solo dígitos en DNI y WhatsApp
    ['alta-dni', 'alta-whatsapp'].forEach(id => {
      $(id)?.addEventListener('input', e => {
        e.target.value = e.target.value.replace(/\D/g, '');
        validar();
      });
    });

    // Autodisparo RENIEC al llegar al 8º dígito (mismo patrón que /caja; anti-rebote:
    // no repite el mismo DNI). El botón "Consultar" y Enter quedan como respaldo.
    let _ultimoDniAlta = '';
    $('alta-dni')?.addEventListener('input', e => {
      const v = e.target.value.trim();
      if (v.length === 8) {
        if (v !== _ultimoDniAlta) { _ultimoDniAlta = v; consultarReniec(); }
      } else {
        _ultimoDniAlta = '';   // si baja de 8, permite re-disparar al volver a 8
      }
    });

    // Enter en DNI → consultar RENIEC
    $('alta-dni')?.addEventListener('keydown', e => {
      if (e.key === 'Enter') { e.preventDefault(); consultarReniec(); }
    });
  }

  return { init: bind };
})();

document.addEventListener('DOMContentLoaded', AltaRapida.init);
window.AltaRapida = AltaRapida;

async function _fraccionarSeleccionado() {
    const wrap = document.getElementById('frac-selector-wrap');
    if (!wrap || !_modalSit) return;
    const checks = wrap.querySelectorAll('.frac-check:checked');
    const debt_ids = Array.from(checks).map(c => parseInt(c.value, 10)).filter(Boolean);
    if (debt_ids.length === 0) { toast('Selecciona al menos un concepto', 'warn'); return; }

    const inicial   = parseFloat(document.getElementById('frac-inicial-actual').value) || 0;
    const numCuotas = parseInt(document.getElementById('frac-num-cuotas').value, 10) || 0;
    let total = 0; checks.forEach(c => { total += parseFloat(c.dataset.balance || 0); });
    total = _fNum(total);
    const saldo   = _fNum(total - inicial);
    const _rep    = _repartoEntero(saldo, numCuotas);
    const mensual = _rep.regular;   // el servidor arma el mismo reparto
    const col = _modalSit.colegiado;

    const msgConfirm =
        `Crear fraccionamiento para ${col?.nombre || ''} (Mat. ${col?.matricula || ''})\n\n` +
        `• Conceptos: ${debt_ids.length}\n` +
        `• Total: S/ ${total.toFixed(2)}\n` +
        `• Inicial: S/ ${inicial.toFixed(2)}\n` +
        `• ${_txtCuotas(_rep)}\n\n` +
        `¿Confirmar?`;

    cajaModal.confirmar(msgConfirm, 'Crear plan', async (ok) => {
        if (!ok) return;
        const btn = document.getElementById('btn-fraccionar-seleccionado');
        if (btn) { btn.disabled = true; btn.textContent = 'Creando…'; }
        try {
            const r = await fetch('/api/secretaria/registrar-fraccionamiento', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    colegiado_id: col.id,
                    deuda_ids: debt_ids,
                    n_cuotas: numCuotas,
                    monto_cuota_inicial: inicial,
                    monto_cuota_mensual: mensual,
                    nota: 'Creado desde modal de Caja (zClaude-77)',
                }),
            });
            const data = await r.json().catch(() => ({}));
            if (!r.ok) {
                const detalle = (data && (data.detail || data.message)) || `HTTP ${r.status}`;
                const txt = Array.isArray(detalle)
                    ? detalle.map(x => x.msg || JSON.stringify(x)).join('; ')
                    : detalle;
                toast(`Error al crear plan: ${txt}`, 'err');
                if (btn) { btn.disabled = false; btn.textContent = 'FRACCIONAR LO SELECCIONADO'; }
                return;
            }
            // zClaude-84: refrescar deudas y agregar la cuota inicial al carrito.
            // El backend ahora crea filas en `debts` para la cuota 0 (inicial)
            // y las cuotas 1..N. Sandra debe poder cobrar la inicial de inmediato.
            let msgExtra = '';
            try {
                if (typeof cargarDeudas === 'function' && col?.id) {
                    await cargarDeudas(col.id);
                }
                const debtIdInicial = data.cuota_inicial_debt_id;
                const montoInicial  = Number(data.cuota_inicial_monto || 0);
                if (debtIdInicial && montoInicial > 0) {
                    const yaEnCarrito = carrito.some(
                        x => x.tipo === 'deuda' && x.deuda_id === debtIdInicial
                    );
                    const enListado = (deudasDisp || []).some(d => d.id === debtIdInicial);
                    if (!yaEnCarrito && enListado && typeof togDeuda === 'function') {
                        togDeuda(debtIdInicial);
                        msgExtra = ` Cuota inicial S/ ${montoInicial.toFixed(2)} agregada al carrito.`;
                    } else if (!yaEnCarrito && !enListado) {
                        msgExtra = ` Cuota inicial S/ ${montoInicial.toFixed(2)} pendiente de agregar manualmente (debt ${debtIdInicial}).`;
                    }
                } else {
                    msgExtra = ' Sin cuota inicial cobrable.';
                }
            } catch (eAdd) {
                console.warn('[zClaude-84] no se pudo agregar cuota inicial al carrito:', eAdd);
                msgExtra = ' (cuota inicial pendiente de agregar manualmente)';
            }
            toast(`✓ ${data.mensaje || 'Plan creado'}.${msgExtra}`, 'ok');
            cerrarModalInhabil();
            refrescarCabeceraCol();   // tanda 13: condición y deuda al día sin volver a buscarlo
        } catch (e) {
            console.error('[zClaude-77] error:', e);
            toast('Error de conexión al crear el plan', 'err');
            if (btn) { btn.disabled = false; btn.textContent = 'FRACCIONAR LO SELECCIONADO'; }
        }
    }, false);
}

/* ════════════════════════════════════════════════════════════════
   zClaude-95b — Wiring del módulo Bingazo en la ficha del colegiado
   Agrega la lógica de carga de la 4ta pestaña 🎯 Bingazo del modal.
   Al activar la pestaña, llama a window.BingazoPanel.montarFicha().
   NOTA: _modalSit es un `let` de módulo (no existe como window._modalSit),
   por eso se referencia directamente vía closure.
   ════════════════════════════════════════════════════════════════ */
(function(){
    const _tabModalPrev_z95b = window._tabModal;
    window._tabModal = function(tab) {
        if (typeof _tabModalPrev_z95b === 'function') _tabModalPrev_z95b(tab);
        if (tab === 'bingazo') {
            const wrap = document.getElementById('bingazo-panel-wrap');
            if (!wrap) return;
            const colId = (typeof _modalSit !== 'undefined' && _modalSit && _modalSit.colegiado)
                ? _modalSit.colegiado.id : null;
            if (!colId) {
                wrap.innerHTML = '<div style="text-align:center;padding:24px;color:#f87171;font-size:12px">⚠ No se identificó al colegiado</div>';
                return;
            }
            if (!window.BingazoPanel || typeof window.BingazoPanel.montarFicha !== 'function') {
                wrap.innerHTML = '<div style="text-align:center;padding:24px;color:#f87171;font-size:12px">⚠ Módulo BingazoPanel no cargado</div>';
                return;
            }
            wrap.innerHTML = '<div style="text-align:center;padding:24px;color:#64748b;font-size:12px">Cargando Bingazo…</div>';
            try {
                window.BingazoPanel.montarFicha(colId, wrap);
            } catch (e) {
                console.error('[Bingazo] Error montando ficha:', e);
                wrap.innerHTML = '<div style="text-align:center;padding:24px;color:#f87171;font-size:12px">⚠ Error: ' + (e.message || e) + '</div>';
            }
        }
    };
})();