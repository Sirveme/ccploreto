/* static/js/consultas/tabla.js — Componente común del Mega Módulo de Consultas (tanda 50, etapa 1).
 * Pinta filtros, totales y una tabla estilo Excel a partir de la definición que da el servidor
 * (/api/mega-consultas/{clave}/opciones). La paginación es EN SERVIDOR (25 filas).
 * 100% lectura. Sin librerías. Todo texto que viene de la base se escapa antes de pintarse.
 */
(function () {
  'use strict';

  const raiz = document.getElementById('consulta');
  if (!raiz) return;
  const CLAVE = raiz.dataset.clave;
  const API = '/api/mega-consultas/' + encodeURIComponent(CLAVE);
  const el = id => document.getElementById(id);
  const nf = new Intl.NumberFormat('es-PE');
  const sol = new Intl.NumberFormat('es-PE', { minimumFractionDigits: 2, maximumFractionDigits: 2 });

  let DEF = null;        // definición (columnas, filtros, órdenes)
  let PAGE = 1;
  let PAGES = 1;
  let pidiendo = 0;      // descarta respuestas viejas si el usuario cambia rápido

  function esc(v) {
    return String(v == null ? '' : v)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function estado(msg, error) {
    const e = el('estado');
    e.textContent = msg || '';
    e.className = 'estado' + (error ? ' error' : '');
  }

  async function pedir(url) {
    const r = await fetch(url, { credentials: 'same-origin', headers: { 'Accept': 'application/json' } });
    if (r.status === 401) { location.href = '/'; throw new Error('Sesión vencida'); }
    let cuerpo = null;
    try { cuerpo = await r.json(); } catch (_) { /* respuesta no JSON */ }
    if (!r.ok) throw new Error((cuerpo && cuerpo.detail) || ('Error ' + r.status));
    return cuerpo;
  }

  // ── Filtros ───────────────────────────────────────────────────────────────
  function valoresActuales() {
    const p = new URLSearchParams();
    if (!DEF) return p;
    for (const f of DEF.filtros) {
      if (f.tipo === 'multi') {
        document.querySelectorAll('input[data-multi="' + f.clave + '"]:checked')
          .forEach(i => p.append(f.clave, i.value));
      } else {
        const n = el('f_' + f.clave);
        if (n && n.value !== '') p.set(f.clave, n.value.trim());
      }
    }
    p.set('orden', el('orden').value || DEF.orden_defecto);
    return p;
  }

  function pintarFiltros(def, previos) {
    const cont = el('filtros');
    let h = '';
    for (const f of def.filtros) {
      const id = 'f_' + f.clave;
      if (f.tipo === 'opcion') {
        const actual = previos && previos.has(f.clave) ? previos.get(f.clave) : String(f.defecto);
        const hay = (f.opciones || []).some(o => String(o.valor) === actual);
        const sel = hay ? actual : String(f.defecto);
        const ancho = f.clave === 'concepto' ? ' class="ancho"' : '';
        h += '<div class="f"><label for="' + id + '">' + esc(f.etiqueta) + '</label><select id="' + id + '"' + ancho + '>';
        for (const o of (f.opciones || [])) {
          const v = String(o.valor);
          h += '<option value="' + esc(v) + '"' + (v === sel ? ' selected' : '') + '>' + esc(o.etiqueta) + '</option>';
        }
        h += '</select>' + (f.ayuda ? '<div class="ayuda">' + esc(f.ayuda) + '</div>' : '') + '</div>';
      } else if (f.tipo === 'multi') {
        const marcados = previos && previos.getAll(f.clave).length ? previos.getAll(f.clave) : (f.defecto || []).map(String);
        h += '<div class="f"><span class="lbl">' + esc(f.etiqueta) + '</span><div class="multi">';
        for (const o of (f.opciones || [])) {
          const v = String(o.valor);
          const on = marcados.includes(v);
          h += '<label class="chk' + (on ? ' on' : '') + '"><input type="checkbox" data-multi="' + esc(f.clave) +
               '" value="' + esc(v) + '"' + (on ? ' checked' : '') + '>' + esc(o.etiqueta) + '</label>';
        }
        h += '</div>' + (f.ayuda ? '<div class="ayuda">' + esc(f.ayuda) + '</div>' : '') + '</div>';
      } else {
        const v = previos && previos.has(f.clave) ? previos.get(f.clave) : '';
        h += '<div class="f"><label for="' + id + '">' + esc(f.etiqueta) + '</label><input type="text" id="' + id +
             '" maxlength="80" autocomplete="off" value="' + esc(v) + '" placeholder="Ej. 10-1311 o PÉREZ"></div>';
      }
    }
    cont.innerHTML = h;

    // Eventos: los selects consultan al cambiar; el concepto recalcula la lista de años.
    for (const f of def.filtros) {
      const n = el('f_' + f.clave);
      if (f.tipo === 'opcion' && n) {
        n.addEventListener('change', () => {
          const dependientes = def.filtros.filter(x => x.depende_de === f.clave);
          if (dependientes.length) recargarOpciones().then(buscar);
          else buscar();
        });
      } else if (f.tipo === 'texto' && n) {
        n.addEventListener('keydown', ev => { if (ev.key === 'Enter') buscar(); });
      }
    }
    cont.querySelectorAll('input[type=checkbox]').forEach(i => i.addEventListener('change', () => {
      i.parentElement.classList.toggle('on', i.checked);
      buscar();
    }));
  }

  function pintarOrden(def) {
    const s = el('orden');
    const actual = s.value || def.orden_defecto;
    s.innerHTML = def.ordenes.map(o => '<option value="' + esc(o.valor) + '"' +
      (o.valor === actual ? ' selected' : '') + '>' + esc(o.etiqueta) + '</option>').join('');
  }

  function pintarCabecera(def) {
    let h = '<tr><th class="num">#</th>';
    for (const c of def.columnas) h += '<th' + (c.tipo === 'monto' ? ' class="num"' : '') + '>' + esc(c.etiqueta) + '</th>';
    el('thead').innerHTML = h + '</tr>';
  }

  async function recargarOpciones() {
    const previos = valoresActuales();
    const def = await pedir(API + '/opciones?' + previos.toString());
    DEF = def;
    pintarFiltros(def, previos);
  }

  // ── Datos ─────────────────────────────────────────────────────────────────
  function celda(c, fila) {
    const v = fila[c.clave];
    if (c.tipo === 'monto') return '<td class="num">' + esc(sol.format(Number(v || 0))) + '</td>';
    if (c.tipo === 'mono') return '<td class="mono">' + esc(v) + '</td>';
    if (c.tipo === 'condicion') return '<td class="cond-' + esc(fila.condicion_clave || '') + '">' + esc(v) + '</td>';
    if (c.tipo === 'estado') return '<td class="est-' + esc(fila.estado_clave || '') + '">' + esc(v) + '</td>';
    return '<td>' + esc(v) + '</td>';
  }

  function pintarDatos(d) {
    el('criterio').innerHTML = '<b>Criterio aplicado:</b> ' + esc(d.criterio);

    const t = d.totales || {};
    el('totChips').innerHTML =
      '<div class="tchip main"><div class="l">Deudores (colegiados)</div><div class="v">' + esc(nf.format(t.deudores || 0)) + '</div></div>' +
      '<div class="tchip"><div class="l">Deudas (filas)</div><div class="v">' + esc(nf.format(t.deudas || 0)) + '</div></div>' +
      '<div class="tchip main"><div class="l">Monto adeudado</div><div class="v">S/ ' + esc(sol.format(t.monto || 0)) + '</div></div>';
    const g = t.por_estado || [];
    el('totGrupos').innerHTML = g.length ? (
      '<table><thead><tr><th>Estado</th><th class="num">Deudores</th><th class="num">Deudas</th><th class="num">Monto</th></tr></thead><tbody>' +
      g.map(x => '<tr><td>' + esc(x.etiqueta) + '</td><td class="num">' + esc(nf.format(x.deudores)) + '</td><td class="num">' +
        esc(nf.format(x.deudas)) + '</td><td class="num">' + esc(sol.format(x.monto)) + '</td></tr>').join('') +
      '</tbody></table><div class="nota">' + esc(t.nota || '') + '</div>') : '';
    el('totales').style.display = 'block';

    const pg = d.pagina;
    PAGE = pg.page; PAGES = pg.pages;
    const base = (pg.page - 1) * pg.size;
    const cols = DEF.columnas;
    el('tbody').innerHTML = (d.filas || []).map((f, i) =>
      '<tr><td class="idx">' + (base + i + 1) + '</td>' + cols.map(c => celda(c, f)).join('') + '</tr>').join('') ||
      '<tr><td colspan="' + (cols.length + 1) + '" style="text-align:center;color:var(--muted)">Sin resultados para el filtro.</td></tr>';
    el('pagInfo').textContent = nf.format(pg.total) + ' fila(s) · página ' + nf.format(pg.page) + ' de ' + nf.format(pg.pages);
    el('prev').disabled = pg.page <= 1;
    el('next').disabled = pg.page >= pg.pages;
    el('salida').style.display = 'block';
  }

  async function cargar() {
    const n = ++pidiendo;
    estado('Consultando…');
    const p = valoresActuales();
    p.set('page', String(PAGE));
    try {
      const d = await pedir(API + '?' + p.toString());
      if (n !== pidiendo) return;
      estado('');
      pintarDatos(d);
    } catch (e) {
      if (n !== pidiendo) return;
      estado(e.message || String(e), true);
    }
  }

  function buscar() { PAGE = 1; cargar(); }

  async function iniciar() {
    try {
      estado('Cargando…');
      DEF = await pedir(API + '/opciones');
      pintarOrden(DEF);
      pintarCabecera(DEF);
      pintarFiltros(DEF, null);
      el('btnBuscar').addEventListener('click', buscar);
      el('btnLimpiar').addEventListener('click', async () => {
        DEF = await pedir(API + '/opciones');
        el('orden').value = DEF.orden_defecto;
        pintarFiltros(DEF, null);
        buscar();
      });
      el('orden').addEventListener('change', buscar);
      el('prev').addEventListener('click', () => { if (PAGE > 1) { PAGE--; cargar(); } });
      el('next').addEventListener('click', () => { if (PAGE < PAGES) { PAGE++; cargar(); } });
      await cargar();
    } catch (e) {
      estado(e.message || String(e), true);
    }
  }

  document.addEventListener('DOMContentLoaded', iniciar);
})();
