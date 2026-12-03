/* Panel de Parámetros del Sistema (Administrador) — sección Fraccionamiento primero.
   Lectura: GET /api/admin/parametros[/{seccion}]. Escritura: POST /api/admin/parametros.
   Historial: GET /api/admin/parametros/{seccion}/{clave}/historial.
   Auth por cookie (same-origin); vanilla JS; sin alert/confirm/prompt nativos. */
(function () {
  "use strict";

  var API = "/api/admin/parametros";
  var seccionActual = null;
  var pendiente = null; // {seccion, clave, valor, etiqueta, esBool, advertirPerdida}

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }

  function toast(msg, ok) {
    var t = document.getElementById("pxToast");
    t.textContent = msg;
    t.style.background = ok === false ? "#dc2626" : "#10b981";
    t.style.display = "block";
    clearTimeout(t._t);
    t._t = setTimeout(function () { t.style.display = "none"; }, ok === false ? 5000 : 3200);
  }

  function fmtValor(p) {
    if (p.tipo === "booleano") return p.valor ? "Sí" : "No";
    if (p.valor == null && VACIABLES[p.clave]) return TXT_VACIO;
    return p.valor;
  }

  // Tanda 37 — Refinanciamiento: textos de las opciones y claves que admiten «vacío».
  var TXT_VACIO = "vacío (usa el de Fraccionamiento)";
  var VACIABLES = { inicial_pct: 1, inicial_monto_min: 1 };
  var NIVELES = [["ninguna", "Ninguna (sin aprobación)"], ["previa", "Previa (siempre, antes de cobrar la inicial)"],
                 ["por_umbral", "Por umbral (solo si el total supera el umbral)"]];
  var TIPOS_PLAN = [["activo_al_dia", "Plan vigente al día"], ["activo_con_atrasos", "Plan vigente con cuotas atrasadas"],
                    ["perdido", "Plan declarado perdido"]];
  // Tanda 43 — plan migrado (una sola fecha de vencimiento) con saldo incierto.
  var MODOS_MIGRADO = [["bloquear", "Bloquear (exige conciliar antes)"],
                       ["advertir", "Advertir y registrar (casilla «Entiendo el riesgo» + motivo)"],
                       ["permitir", "Permitir (sin aviso)"]];
  var URL_INFORME_INCIERTO = "/api/secretaria/refinanciamientos/saldo-incierto?formato=csv";

  // ── Carga inicial: secciones → selector ──
  // Lista determinística: Fraccionamiento · Refinanciamiento (parámetros versionados)
  // + Condiciones y Exoneraciones (bloque especial #secCondiciones). Dedupe defensivo.
  function poblarSecciones(secs) {
    var sel = document.getElementById("selSeccion");
    sel.innerHTML = "";
    var vistos = {};
    (secs || []).forEach(function (s) {
      if (!s || !s.seccion) return;
      if (vistos[s.seccion]) return;                        // evita duplicados
      // Tanda 47: + pronto_pago (tanda 45), para que el Administrador vea y edite la campaña.
      if (s.seccion !== "fraccionamiento" && s.seccion !== "refinanciamiento" && s.seccion !== "conciliacion"
          && s.seccion !== "pronto_pago") return;
      vistos[s.seccion] = 1;
      var o = document.createElement("option");
      o.value = s.seccion; o.textContent = s.etiqueta || s.seccion;
      sel.appendChild(o);
    });
    // asegura que ambas estén aunque la API no las devuelva
    [["fraccionamiento", "Fraccionamiento de deuda"], ["refinanciamiento", "Refinanciamiento de deuda"]]
      .forEach(function (p) {
        if (!vistos[p[0]]) {
          var o = document.createElement("option");
          o.value = p[0]; o.textContent = p[1]; sel.appendChild(o); vistos[p[0]] = 1;
        }
      });
    // sección especial (no es de parámetros versionados)
    var oc = document.createElement("option");
    oc.value = "condiciones"; oc.textContent = "Condiciones y Exoneraciones";
    sel.appendChild(oc);

    if (sel.options.length) { sel.value = "fraccionamiento"; aplicarSeccion(); }
    sel.onchange = aplicarSeccion;
  }

  // Cambia el contenido visible según la sección elegida (arregla el "no cambia").
  function aplicarSeccion() {
    var sel = document.getElementById("selSeccion");
    seccionActual = sel.value;
    var esCond = (sel.value === "condiciones");
    var sheet = document.querySelector(".px-sheet");
    var nota = document.getElementById("pxNotaFijos");
    var cond = document.getElementById("secCondiciones");
    if (sheet) sheet.style.display = esCond ? "none" : "";
    if (nota) nota.style.display = esCond ? "none" : "";
    if (cond) cond.style.display = esCond ? "" : "none";
    var notaSec = document.getElementById("pxNotaSeccion");
    if (notaSec && esCond) notaSec.style.display = "none";  // se re-muestra al cargar Fracc
    document.getElementById("secEtiqueta").textContent = "";
    if (esCond) {
      if (window.pxCargarCondiciones) window.pxCargarCondiciones();   // recarga fresca
    } else {
      cargarSeccion(seccionActual);
    }
  }

  function cargarSecciones() {
    fetch(API, { credentials: "same-origin" })
      .then(function (r) { return r.ok ? r.json() : Promise.reject(r.status); })
      .then(function (d) { poblarSecciones(d.secciones || []); })
      .catch(function () {
        // Fallback robusto: si la lista de secciones no responde (p.ej. endpoint no
        // desplegado), no dejar el panel muerto — cargar la sección por defecto.
        poblarSecciones([{ seccion: "fraccionamiento", etiqueta: "Fraccionamiento de deuda" }]);
      });
  }

  // ── Carga de una sección → tabla ──
  function cargarSeccion(seccion) {
    fetch(API + "/" + encodeURIComponent(seccion), { credentials: "same-origin" })
      .then(function (r) {
        // No enmascarar un error (p.ej. 500) como "sin parámetros": surface el estado real.
        if (!r.ok) return r.text().then(function (t) { return Promise.reject(r.status + " " + (t || "").slice(0, 140)); });
        return r.json();
      })
      .then(function (d) {
        document.getElementById("secEtiqueta").textContent = d.etiqueta || "";
        var nota = document.getElementById("pxNotaSeccion");
        if (nota) {
          if (d.nota) { nota.textContent = d.nota; nota.style.display = ""; }
          else { nota.textContent = ""; nota.style.display = "none"; }
        }
        // Tanda 43: informe para Administración (solo lectura): refinanciamientos creados con saldo incierto.
        var inf = document.getElementById("pxInformeIncierto");
        if (!inf && nota && nota.parentNode && document.createElement) {
          inf = document.createElement("div");
          inf.id = "pxInformeIncierto";
          inf.style.margin = "6px 0 10px";
          nota.parentNode.insertBefore(inf, nota.nextSibling);
        }
        if (inf) {
          var esRefi = seccion === "refinanciamiento";
          inf.innerHTML = esRefi ? '<a class="px-btn px-btn-hist" href="' + URL_INFORME_INCIERTO + '">' +
            'Descargar informe: refinanciamientos con saldo incierto (CSV)</a>' : "";
          inf.style.display = esRefi ? "" : "none";
        }
        // Sección oculta (p. ej. Refinanciamiento): solo la nota, sin tabla ni pie.
        var hoja = document.querySelector(".px-sheet"), pie = document.getElementById("pxNotaFijos");
        if (hoja) hoja.style.display = d.oculta ? "none" : "";
        if (pie) pie.style.display = d.oculta ? "none" : "";
        if (d.oculta) { document.getElementById("tbodyParametros").innerHTML = ""; return; }
        renderTabla(d.parametros || []);
      })
      .catch(function (e) { toast("No se pudo cargar la sección (" + e + ")", false); });
  }

  function renderTabla(params) {
    var editables = params.filter(function (p) { return p.editable; });
    var fijos = params.filter(function (p) { return !p.editable; });
    var html = "";

    editables.forEach(function (p) { html += filaEditable(p); });

    if (fijos.length) {
      html += '<tr class="px-grp"><td colspan="5">No editables (informativos)</td></tr>';
      fijos.forEach(function (p) { html += filaFija(p); });
    }
    document.getElementById("tbodyParametros").innerHTML = html ||
      '<tr><td colspan="5" style="color:#94a3b8">Sin parámetros en esta sección.</td></tr>';
  }

  function filaEditable(p) {
    var id = "in_" + p.clave;
    var input;
    if (seccionActual === "conciliacion" && p.clave === "firmas_requeridas") {
      // Selector único: 1, 2 o 3 firmas.
      var actual = String(parseInt(p.valor, 10) || 2);
      input = '<select class="px-in" id="' + id + '" data-orig="' + actual + '" onchange="pxOnChange(\'' + p.clave + '\')">' +
        ["1", "2", "3"].map(function (n) {
          return '<option value="' + n + '"' + (n === actual ? " selected" : "") + '>' + n + (n === "1" ? " firma" : " firmas") + '</option>';
        }).join("") + '</select>';
    } else if (seccionActual === "conciliacion" && p.clave === "roles_firmantes") {
      // Roles firmantes: casillas (sote nunca firma dinero). El valor se guarda como texto "a,b,c".
      var marcados = String(p.valor || "").split(",").map(function (x) { return x.trim(); });
      input = '<input type="hidden" id="' + id + '" value="' + esc(p.valor) + '" data-orig="' + esc(p.valor) + '">' +
        ["decano", "admin", "tesorero"].map(function (r) {
          return '<label style="display:inline-flex;align-items:center;gap:5px;margin-right:12px;font-size:13px;cursor:pointer">' +
            '<input type="checkbox" class="px-rol" value="' + r + '"' + (marcados.indexOf(r) >= 0 ? " checked" : "") +
            ' onchange="pxOnRoles()"> ' + r + '</label>';
        }).join("");
    } else if (seccionActual === "refinanciamiento" && p.clave === "nivel_aprobacion") {
      var nv = String(p.valor || "ninguna");
      input = '<select class="px-in" id="' + id + '" data-orig="' + esc(nv) + '" onchange="pxOnChange(\'' + p.clave + '\')">' +
        NIVELES.map(function (o) {
          return '<option value="' + o[0] + '"' + (o[0] === nv ? " selected" : "") + '>' + esc(o[1]) + '</option>';
        }).join("") + '</select>';
    } else if (seccionActual === "refinanciamiento" && p.clave === "migrado_saldo_incierto") {
      var mv = String(p.valor || "advertir");
      input = '<select class="px-in" id="' + id + '" data-orig="' + esc(mv) + '" onchange="pxOnChange(\'' + p.clave + '\')">' +
        MODOS_MIGRADO.map(function (o) {
          return '<option value="' + o[0] + '"' + (o[0] === mv ? " selected" : "") + '>' + esc(o[1]) + '</option>';
        }).join("") + '</select>';
    } else if (seccionActual === "refinanciamiento" && p.clave === "que_se_puede") {
      // Casillas: el valor se guarda como texto "a,b,c".
      var tipos = String(p.valor || "").split(",").map(function (x) { return x.trim(); });
      input = '<input type="hidden" id="' + id + '" value="' + esc(p.valor) + '" data-orig="' + esc(p.valor) + '">' +
        TIPOS_PLAN.map(function (o) {
          return '<label style="display:block;font-size:13px;cursor:pointer;margin:2px 0">' +
            '<input type="checkbox" class="px-tipo" value="' + o[0] + '"' + (tipos.indexOf(o[0]) >= 0 ? " checked" : "") +
            ' onchange="pxOnTipos()"> ' + esc(o[1]) + '</label>';
        }).join("");
    } else if (seccionActual === "refinanciamiento" && VACIABLES[p.clave]) {
      // Vacío = usa el de Fraccionamiento: el campo queda en blanco y se puede borrar.
      var v = (p.valor == null) ? "" : String(p.valor);
      input = '<input class="px-in" id="' + id + '" type="number" min="0" step="1" value="' + esc(v) + '" data-orig="' + esc(v) +
        '" placeholder="' + esc(TXT_VACIO) + '" style="width:260px;max-width:100%" oninput="pxOnChange(\'' + p.clave + '\')">' +
        ' <button type="button" class="px-btn px-btn-hist" title="Dejar vacío: usa el de Fraccionamiento" onclick="pxVaciar(\'' + p.clave + '\')">Vaciar</button>';
    } else if (seccionActual === "pronto_pago" && p.clave === "porcentajes") {
      // Tanda 48: 4 filas (mes y %) que arman por detrás el texto «AAAA-MM:%, …»; el texto queda como respaldo.
      input = ppTramosHtml(id, p);
    } else if (p.tipo === "texto") {
      // Parámetros de texto (p. ej. el sustento de la condonación).
      input = '<input class="px-in" style="width:320px;max-width:100%" id="' + id + '" type="text" maxlength="100" value="' + esc(p.valor) +
        '" data-orig="' + esc(p.valor) + '" oninput="pxOnChange(\'' + p.clave + '\')">';
    } else if (p.tipo === "booleano") {
      input = '<select class="px-in" id="' + id + '" data-orig="' + (p.valor ? "true" : "false") + '"' +
        ' onchange="pxOnChange(\'' + p.clave + '\')">' +
        '<option value="true"' + (p.valor ? " selected" : "") + '>Sí</option>' +
        '<option value="false"' + (!p.valor ? " selected" : "") + '>No</option></select>';
    } else {
      input = '<input class="px-in" id="' + id + '" type="number" step="any" value="' + esc(p.valor) +
        '" data-orig="' + esc(p.valor) + '" oninput="pxOnChange(\'' + p.clave + '\')">';
    }
    var desc = ((seccionActual === "refinanciamiento" || seccionActual === "pronto_pago") && p.descripcion) ?   // t47: + pronto_pago
       '<div class="px-desc">' + esc(p.descripcion) + '</div>' : "";
    return '<tr data-clave="' + esc(p.clave) + '" data-tipo="' + p.tipo + '" data-etq="' + esc(p.etiqueta) + '">' +
      '<td>' + esc(p.etiqueta) + desc + '</td>' +
      '<td>' + input + '</td>' +
      '<td class="px-unit">' + esc(p.unidad || "") + '</td>' +
      '<td><button class="px-btn px-btn-save" id="save_' + esc(p.clave) + '" disabled ' +
      'onclick="pxGuardar(\'' + p.clave + '\')">Guardar</button></td>' +
      '<td><button class="px-btn px-btn-hist" onclick="pxHistorial(\'' + esc(p.clave) + '\',\'' + esc(p.etiqueta) + '\')">Historial</button></td>' +
      '</tr>';
  }

  function filaFija(p) {
    return '<tr>' +
      '<td>' + esc(p.etiqueta) + '<div class="px-desc">' + esc(p.descripcion || "") + '</div></td>' +
      '<td class="px-ro">' + esc(fmtValor(p)) + '</td>' +
      '<td class="px-unit">' + esc(p.unidad || "") + '</td>' +
      '<td class="px-lock"><i class="ph ph-lock-simple"></i> no editable</td>' +
      '<td><button class="px-btn px-btn-hist" onclick="pxHistorial(\'' + esc(p.clave) + '\',\'' + esc(p.etiqueta) + '\')">Historial</button></td>' +
      '</tr>';
  }

  // ── Tanda 48: Pronto pago — «Descuento por mes de pago» en filas ──
  var PP_FILAS = 4;
  function ppParse(txt) {
    // «2026-12:30, 2027-01:30» → [{mes:"2026-12", pct:"30"}, …] (lo que no calza queda en «malos»)
    var out = [], malos = [];
    String(txt || "").replace(/;/g, ",").split(",").forEach(function (t) {
      t = t.trim(); if (!t) return;
      var m = /^(\d{4})-(\d{1,2})\s*:\s*(\d+(?:[.,]\d+)?)\s*%?$/.exec(t);
      if (!m) { malos.push(t); return; }
      out.push({ mes: m[1] + "-" + ("0" + parseInt(m[2], 10)).slice(-2), pct: m[3].replace(",", ".") });
    });
    return { tramos: out, malos: malos };
  }
  function ppTramosHtml(id, p) {
    var r = ppParse(p.valor), filas = "";
    for (var k = 0; k < PP_FILAS; k++) {
      var t = r.tramos[k] || { mes: "", pct: "" };
      filas += '<div class="px-pp-fila" style="display:flex;gap:6px;align-items:center;margin:3px 0">' +
        '<input type="month" class="px-in px-ppm" id="pp_mes_' + k + '" value="' + esc(t.mes) + '" style="width:150px" oninput="pxOnTramos()" onchange="pxOnTramos()">' +
        '<input type="number" class="px-in px-ppp" id="pp_pct_' + k + '" min="0" max="99" step="1" value="' + esc(t.pct) + '" style="width:70px" oninput="pxOnTramos()">' +
        '<span class="px-unit">%</span></div>';
    }
    var aviso = (r.tramos.length > PP_FILAS || r.malos.length)
      ? '<div class="px-desc" id="pp_aviso" style="color:#f59e0b">El texto tiene más de ' + PP_FILAS + ' meses o algo que las filas no pueden mostrar: edítelo en el texto de respaldo.</div>'
      : '<div class="px-desc" id="pp_aviso"></div>';
    return '<div id="pp_filas">' + filas + '</div>' + aviso +
      '<div class="px-desc" style="margin-top:4px">Texto (respaldo): ' +
      '<input class="px-in" style="width:320px;max-width:100%" id="' + id + '" type="text" maxlength="100" value="' + esc(p.valor) +
      '" data-orig="' + esc(p.valor) + '" oninput="pxOnTextoTramos()"></div>';
  }
  // Filas → texto
  window.pxOnTramos = function () {
    var partes = [];
    for (var k = 0; k < PP_FILAS; k++) {
      var m = document.getElementById("pp_mes_" + k), q = document.getElementById("pp_pct_" + k);
      var mv = m ? String(m.value).trim() : "", qv = q ? String(q.value).trim() : "";
      if (mv || qv) partes.push(mv + ":" + qv);
    }
    var el = document.getElementById("in_porcentajes");
    if (!el) return;
    el.value = partes.join(", ");
    var av = document.getElementById("pp_aviso"); if (av) av.textContent = "";
    window.pxOnChange("porcentajes");
  };
  // Texto → filas (si se edita a mano el respaldo)
  window.pxOnTextoTramos = function () {
    var el = document.getElementById("in_porcentajes");
    if (!el) return;
    var r = ppParse(el.value);
    for (var k = 0; k < PP_FILAS; k++) {
      var t = r.tramos[k] || { mes: "", pct: "" };
      var m = document.getElementById("pp_mes_" + k), q = document.getElementById("pp_pct_" + k);
      if (m) m.value = t.mes; if (q) q.value = t.pct;
    }
    var av = document.getElementById("pp_aviso");
    if (av) av.textContent = (r.tramos.length > PP_FILAS || r.malos.length)
      ? "El texto tiene más de " + PP_FILAS + " meses o algo que las filas no pueden mostrar." : "";
    window.pxOnChange("porcentajes");
  };
  // Validación de formato antes de guardar (el servidor también la hace: si está mal, la campaña no se ofrece).
  function ppFechaValida(v) {
    var m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(v || "").trim());
    if (!m) return false;
    var d = new Date(Date.UTC(+m[1], +m[2] - 1, +m[3]));
    return d.getUTCFullYear() === +m[1] && d.getUTCMonth() === +m[2] - 1 && d.getUTCDate() === +m[3];
  }
  function ppValidar(clave, valor) {
    if (clave === "fecha_inicio" || clave === "fecha_fin") {
      return ppFechaValida(valor) ? null : "Escriba la fecha como AAAA-MM-DD (por ejemplo 2027-03-31).";
    }
    if (clave !== "porcentajes") return null;
    var trozos = String(valor || "").split(",").map(function (t) { return t.trim(); }).filter(Boolean);
    if (!trozos.length) return "Indique al menos un mes con su porcentaje.";
    var vistos = {};
    for (var i = 0; i < trozos.length; i++) {
      var m = /^(\d{4})-(\d{2}):(\d+(?:\.\d+)?)$/.exec(trozos[i]);
      if (!m) return "«" + trozos[i] + "» no tiene la forma AAAA-MM:% (complete mes y porcentaje en cada fila usada).";
      var mes = parseInt(m[2], 10), pct = parseFloat(m[3]);
      if (mes < 1 || mes > 12) return "«" + trozos[i] + "»: el mes debe ser de 01 a 12.";
      if (!(pct >= 0 && pct < 100)) return "«" + trozos[i] + "»: el porcentaje debe estar entre 0 y 99.";
      var k = m[1] + "-" + m[2];
      if (vistos[k]) return "El mes " + k + " está repetido.";
      vistos[k] = 1;
    }
    return null;
  }
  function ppNormalizar(valor) {
    return String(valor || "").split(",").map(function (t) { return t.trim(); }).filter(Boolean).join(", ");
  }

  // ── Detectar cambio → habilitar Guardar ──
  window.pxOnChange = function (clave) {
    var el = document.getElementById("in_" + clave);
    var btn = document.getElementById("save_" + clave);
    var cambiado = String(el.value) !== String(el.getAttribute("data-orig"));
    btn.disabled = !cambiado;
  };

  // Roles firmantes (conciliación): las casillas alimentan el valor de texto "a,b,c".
  window.pxOnRoles = function () {
    var el = document.getElementById("in_roles_firmantes");
    if (!el) return;
    var sel = Array.prototype.filter.call(document.querySelectorAll(".px-rol"), function (c) { return c.checked; })
      .map(function (c) { return c.value; });
    el.value = sel.join(",");
    window.pxOnChange("roles_firmantes");
  };

  // Tanda 37: tipos de plan que se pueden refinanciar (casillas → texto "a,b,c").
  window.pxOnTipos = function () {
    var el = document.getElementById("in_que_se_puede");
    if (!el) return;
    el.value = Array.prototype.filter.call(document.querySelectorAll(".px-tipo"), function (c) { return c.checked; })
      .map(function (c) { return c.value; }).join(",");
    window.pxOnChange("que_se_puede");
  };

  // Tanda 37: dejar vacía la inicial propia (vuelve a usar la de Fraccionamiento).
  window.pxVaciar = function (clave) {
    var el = document.getElementById("in_" + clave);
    if (!el) return;
    el.value = "";
    window.pxOnChange(clave);
  };

  // ── Guardar → abrir modal motivo (con aviso perdida_automatica) ──
  window.pxGuardar = function (clave) {
    var tr = document.querySelector('tr[data-clave="' + clave + '"]');
    var tipo = tr.getAttribute("data-tipo");
    var etq = tr.getAttribute("data-etq");
    var el = document.getElementById("in_" + clave);
    var esBool = tipo === "booleano";
    var esTexto = tipo === "texto";
    var vacio = (seccionActual === "refinanciamiento" && VACIABLES[clave] && String(el.value).trim() === "");
    var valor = vacio ? null : esBool ? (el.value === "true") : esTexto ? String(el.value).trim() : parseFloat(el.value);

    if (esTexto && !valor) { toast((clave === "roles_firmantes" || clave === "que_se_puede") ? "Marca al menos una opción" : "El texto no puede quedar vacío", false); return; }
    if (seccionActual === "pronto_pago") {   // tanda 48: formato revisado antes de guardar
      var errPP = ppValidar(clave, valor);
      if (errPP) { toast(errPP, false); return; }
      if (clave === "porcentajes") { valor = ppNormalizar(valor); }
    }
    if (!vacio && !esBool && !esTexto && isNaN(valor)) { toast("Valor no numérico", false); return; }

    pendiente = { seccion: seccionActual, clave: clave, valor: valor, etiqueta: etq, esBool: esBool };

    document.getElementById("motivoResumen").innerHTML =
      "<b>" + esc(etq) + "</b>: nuevo valor <b>" + esc(vacio ? TXT_VACIO : esBool ? (valor ? "Sí" : "No") : valor) + "</b>";

    var warn = document.getElementById("motivoWarn");
    if (seccionActual === "fraccionamiento" && clave === "perdida_automatica" && valor === true) {
      warn.innerHTML = "⚠️ El <b>ejecutor de pérdida automática aún no existe</b>. Activarlo " +
        "<b>no tendrá efecto</b> hasta construirlo (hoy la pérdida es manual). Puedes guardar igual.";
      warn.style.display = "block";
    } else {
      warn.style.display = "none";
    }
    document.getElementById("motivoTexto").value = "";
    document.getElementById("modalMotivo").style.display = "block";
  };

  window.pxCerrarMotivo = function () {
    document.getElementById("modalMotivo").style.display = "none";
    pendiente = null;
  };

  window.pxConfirmarGuardado = function () {
    if (!pendiente) return;
    var motivo = document.getElementById("motivoTexto").value.trim();
    var btn = document.getElementById("btnConfirmarMotivo");
    btn.disabled = true;
    fetch(API, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        seccion: pendiente.seccion, clave: pendiente.clave,
        valor: pendiente.valor, motivo: motivo
      })
    })
      .then(function (r) { return r.json().then(function (j) { return { ok: r.ok, j: j }; }); })
      .then(function (res) {
        btn.disabled = false;
        if (!res.ok) { toast(res.j.detail || "No se pudo guardar", false); return; }
        document.getElementById("modalMotivo").style.display = "none";
        toast("Guardado. Versión #" + res.j.nuevo_id + " creada.", true);
        if (res.j.advertencia) { setTimeout(function () { toast(res.j.advertencia, false); }, 300); }
        var pend = pendiente; pendiente = null;
        cargarSeccion(pend.seccion); // refresca valores + deshabilita Guardar
      })
      .catch(function () { btn.disabled = false; toast("Error de red al guardar", false); });
  };

  // ── Historial ──
  window.pxHistorial = function (clave, etiqueta) {
    document.getElementById("histTitulo").textContent = "Historial · " + etiqueta;
    document.getElementById("tbodyHistorial").innerHTML =
      '<tr><td colspan="5" style="color:#94a3b8">Cargando…</td></tr>';
    document.getElementById("modalHistorial").style.display = "block";
    fetch(API + "/" + encodeURIComponent(seccionActual) + "/" + encodeURIComponent(clave) + "/historial",
      { credentials: "same-origin" })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        var rows = (d.versiones || []).map(function (v) {
          var vig = esc(v.vigencia_desde || "?") + " → " + (v.vigencia_hasta ? esc(v.vigencia_hasta) : "<b>vigente</b>");
          return "<tr><td>" + vig + "</td><td>" + esc(v.valor == null && VACIABLES[clave] ? TXT_VACIO : v.valor) + "</td><td>" + esc(v.origen) +
            "</td><td>" + esc(v.cambio == null ? "—" : v.cambio) + "</td><td>" + esc(v.motivo || "") + "</td></tr>";
        }).join("");
        document.getElementById("tbodyHistorial").innerHTML = rows ||
          '<tr><td colspan="5" style="color:#94a3b8">Sin versiones.</td></tr>';
      })
      .catch(function () {
        document.getElementById("tbodyHistorial").innerHTML =
          '<tr><td colspan="5" style="color:#dc2626">No se pudo cargar el historial.</td></tr>';
      });
  };

  window.pxCerrarHistorial = function () {
    document.getElementById("modalHistorial").style.display = "none";
  };

  document.addEventListener("DOMContentLoaded", cargarSecciones);
})();
