/* Conciliar deuda — botón y modal de la ficha del colegiado (Secretaría).
   Solo aparece para los ROLES FIRMANTES (lo decide el servidor en /config).
   Flujo: monto fijado + motivo → vista previa → crear acta (cuenta como 1ª firma).
   Tanda 36: base = deuda EXIGIBLE (la de la franja; «por vencer» aparte y nunca se toca); regla visible (de la más
   antigua a la más reciente; periodo de solo año = diciembre); «Elegir líneas» plegado; lo que se firma es la lista de
   líneas de la vista previa (el monto solo ayuda a calcular).
   Vanilla JS, sin alert/confirm/prompt nativos. Tema oscuro, sin blanco puro. */
(function () {
  "use strict";

  var API = "/api/conciliacion-deuda";
  var cfg = null;          // {firmas_requeridas, roles_firmantes, puedo_firmar}
  var col = null;          // colegiado de la ficha
  var previa = null;       // última vista previa válida
  var plan = null;         // tanda 31: plan activo del colegiado (resumen + si se puede declarar la pérdida)
  var base = null;         // tanda 36: /deuda (exigible, por vencer, líneas en el orden de la regla)

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function soles(n) { return "S/ " + Number(n || 0).toLocaleString("es-PE", { minimumFractionDigits: 2, maximumFractionDigits: 2 }); }
  function $(id) { return document.getElementById(id); }
  var COND = { habil: "Hábil", inhabil: "Inhábil", vitalicio: "Vitalicio", suspendido: "Suspendido", fallecido: "Fallecido", retirado: "Retirado" };
  function cond(c) { return COND[c] || c || "—"; }

  function estilos() {
    if ($("cdx-css")) return;
    var s = document.createElement("style");
    s.id = "cdx-css";
    s.textContent =
      ".cdx-btn{display:none;font-size:11px;font-weight:600;color:#c7d2fe;background:rgba(99,102,241,.14);" +
      "border:1px solid rgba(99,102,241,.45);border-radius:6px;padding:4px 10px;margin-left:8px;cursor:pointer}" +
      ".cdx-btn:hover{background:rgba(99,102,241,.26)}" +
      ".cdx-fondo{display:none;position:fixed;inset:0;background:rgba(0,0,0,.66);z-index:10050;align-items:flex-start;justify-content:center;padding:28px 14px;overflow:auto}" +
      ".cdx-caja{background:#181a20;color:#e8e8ed;border:1px solid rgba(255,255,255,.1);border-radius:12px;max-width:640px;width:100%;padding:22px 24px;box-shadow:0 18px 50px rgba(0,0,0,.6)}" +
      ".cdx-caja h3{margin:0 0 2px;font-size:17px;color:#c7d2fe}" +
      ".cdx-sub{font-size:12px;color:#8b8d97;margin-bottom:14px}" +
      ".cdx-fila{display:flex;gap:12px;flex-wrap:wrap;margin-bottom:12px}" +
      ".cdx-dato{flex:1;min-width:150px;background:#1e2028;border:1px solid rgba(255,255,255,.06);border-radius:8px;padding:9px 12px}" +
      ".cdx-dato small{display:block;font-size:10.5px;color:#8b8d97;text-transform:uppercase;letter-spacing:.04em}" +
      ".cdx-dato b{font-size:16px;font-variant-numeric:tabular-nums}" +
      ".cdx-lbl{display:block;font-size:12px;color:#8b8d97;margin:10px 0 4px}" +
      ".cdx-in{width:100%;box-sizing:border-box;background:#0f1117;color:#e8e8ed;border:1px solid rgba(255,255,255,.14);border-radius:8px;padding:9px 11px;font-size:14px;font-family:inherit}" +
      ".cdx-in:focus{outline:none;border-color:#6366f1}" +
      ".cdx-prev{margin-top:14px;border:1px solid rgba(255,255,255,.08);border-radius:8px;overflow:hidden;display:none}" +
      ".cdx-prev table{width:100%;border-collapse:collapse;font-size:12.5px}" +
      ".cdx-prev th{background:#0f1117;color:#8b8d97;text-align:left;font-weight:600;font-size:10.5px;text-transform:uppercase;padding:7px 10px}" +
      ".cdx-prev td{padding:7px 10px;border-top:1px solid rgba(255,255,255,.05)}" +
      ".cdx-num{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}" +
      ".cdx-res{padding:10px 12px;background:#1e2028;font-size:13px;line-height:1.6}" +
      ".cdx-aviso{margin-top:10px;padding:9px 12px;border-radius:8px;font-size:12.5px;display:none}" +
      ".cdx-aviso.err{display:block;background:rgba(239,68,68,.12);border:1px solid rgba(239,68,68,.4);color:#fca5a5}" +
      ".cdx-aviso.ok{display:block;background:rgba(52,211,153,.12);border:1px solid rgba(52,211,153,.4);color:#6ee7b7}" +
      ".cdx-aviso.warn{display:block;background:rgba(245,158,11,.12);border:1px solid rgba(245,158,11,.4);color:#fcd34d}" +
      ".cdx-pie{display:flex;justify-content:flex-end;gap:10px;margin-top:16px;flex-wrap:wrap}" +
      ".cdx-b{border:0;border-radius:8px;padding:9px 16px;font-size:13px;font-weight:600;cursor:pointer}" +
      ".cdx-b.sec{background:#1e2028;color:#c9cbd3;border:1px solid rgba(255,255,255,.1)}" +
      ".cdx-b.pri{background:#4f46e5;color:#eef2ff}" +
      ".cdx-b[disabled]{background:#2a2c35;color:#6b6d77;cursor:not-allowed}" +
      ".cdx-plan{display:none;margin:4px 0 10px;border:1px solid rgba(245,158,11,.35);border-radius:8px;background:rgba(245,158,11,.06);padding:10px 12px;font-size:12.5px;line-height:1.55}" +
      ".cdx-plan h4{margin:0 0 6px;font-size:13px;color:#fcd34d}" +
      ".cdx-plan table{width:100%;border-collapse:collapse;margin:4px 0 8px}" +
      ".cdx-plan td{padding:3px 0;border-top:1px solid rgba(255,255,255,.05)}" +
      ".cdx-chk{display:flex;gap:8px;align-items:flex-start;font-weight:600;color:#e8e8ed;cursor:pointer}" +
      ".cdx-chk input{margin-top:3px;width:16px;height:16px;accent-color:#f59e0b}" +
      ".cdx-chk.off{color:#6b6d77;cursor:not-allowed}" +
      ".cdx-nota{color:#8b8d97;font-size:11.5px;margin-top:4px}" +
      ".cdx-regla{font-size:11.5px;color:#a5b4fc;background:rgba(99,102,241,.08);border:1px solid rgba(99,102,241,.25);border-radius:8px;padding:7px 10px;margin-top:8px;line-height:1.5}" +
      ".cdx-elegir{margin-top:10px;border:1px solid rgba(255,255,255,.08);border-radius:8px;background:#14161c}" +
      ".cdx-elegir summary{cursor:pointer;padding:8px 12px;font-size:12.5px;color:#c7d2fe;font-weight:600}" +
      ".cdx-elegir table{width:100%;border-collapse:collapse;font-size:12px}" +
      ".cdx-elegir th{color:#8b8d97;text-align:left;font-weight:600;font-size:10.5px;text-transform:uppercase;padding:6px 8px;background:#0f1117}" +
      ".cdx-elegir td{padding:5px 8px;border-top:1px solid rgba(255,255,255,.05)}" +
      ".cdx-elegir input[type=number]{width:92px;background:#0f1117;color:#e8e8ed;border:1px solid rgba(255,255,255,.14);border-radius:6px;padding:4px 6px;font-size:12px;text-align:right}" +
      ".cdx-elegir input[type=checkbox]{width:15px;height:15px;accent-color:#6366f1}" +
      ".cdx-suma{padding:8px 12px;font-size:12px;color:#c9cbd3;border-top:1px solid rgba(255,255,255,.06)}" +
      ".cdx-pv td{color:#6b6d77}" +
      ".cdx-cond{padding:10px 12px;font-size:12.5px;line-height:1.6;border-top:1px solid rgba(255,255,255,.06)}" +
      ".cdx-cond .av{color:#fcd34d}" +
      ".cdx-conf{margin:4px 0 10px;border:1px solid rgba(34,197,94,.35);border-radius:8px;background:rgba(34,197,94,.06);padding:8px 12px}" +
      ".cdx-conf .cdx-chk input{accent-color:#22c55e}";
    document.head.appendChild(s);
  }

  function modal() {
    if ($("cdx-fondo")) return;
    var d = document.createElement("div");
    d.id = "cdx-fondo"; d.className = "cdx-fondo";
    d.innerHTML =
      '<div class="cdx-caja" role="dialog" aria-modal="true" aria-labelledby="cdx-titulo">' +
      '<h3 id="cdx-titulo">Conciliar deuda</h3>' +
      '<div class="cdx-sub" id="cdx-quien"></div>' +
      '<div class="cdx-fila">' +
      '<div class="cdx-dato"><small>Deuda exigible</small><b id="cdx-actual">—</b></div>' +
      '<div class="cdx-dato"><small>Por vencer (no entra)</small><b id="cdx-porvencer" style="color:#fcd34d">—</b></div>' +
      '<div class="cdx-dato"><small>Condición</small><b id="cdx-cond">—</b></div>' +
      '<div class="cdx-dato"><small>Firmas requeridas</small><b id="cdx-firmas">—</b></div>' +
      '</div>' +
      '<div class="cdx-plan" id="cdx-plan"></div>' +
      // Tanda 44: conciliación confirmatoria (rebaja S/ 0)
      '<div class="cdx-conf" id="cdx-conf"><label class="cdx-chk" id="cdx-conf-lbl"><input type="checkbox" id="cdx-chk-conf"> ' +
      '<span>Confirmar la deuda sin cambios</span></label><div class="cdx-nota" id="cdx-conf-nota"></div></div>' +
      '<label class="cdx-lbl" for="cdx-monto">Deuda exigible que debe quedar (S/)</label>' +
      '<input class="cdx-in" id="cdx-monto" type="number" min="0" step="0.01" inputmode="decimal">' +
      '<div class="cdx-regla" id="cdx-regla"></div>' +
      '<details class="cdx-elegir" id="cdx-elegir"><summary>Elegir líneas</summary><div id="cdx-elegir-cuerpo"></div></details>' +
      '<label class="cdx-lbl" for="cdx-motivo">Motivo del acta (una sola glosa; el detalle por línea lo guarda el sistema)</label>' +
      '<textarea class="cdx-in" id="cdx-motivo" rows="3" maxlength="1000" placeholder="Ej.: Ficha física y vouchers revisados con el colegiado el ..."></textarea>' +
      '<div class="cdx-prev" id="cdx-prev"></div>' +
      '<div class="cdx-aviso" id="cdx-aviso"></div>' +
      '<div class="cdx-pie">' +
      '<button class="cdx-b sec" id="cdx-cerrar" type="button">Cerrar</button>' +
      '<button class="cdx-b sec" id="cdx-ver" type="button">Ver vista previa</button>' +
      '<button class="cdx-b pri" id="cdx-crear" type="button" disabled>Crear acta y firmar</button>' +
      '</div></div>';
    document.body.appendChild(d);
    $("cdx-cerrar").onclick = cerrar;
    $("cdx-ver").onclick = verPrevia;
    $("cdx-crear").onclick = crear;
    $("cdx-chk-conf").onchange = alCambiarConfirma;          // tanda 44
    $("cdx-monto").oninput = function () { invalidar(); sumaElegidas(); };
    $("cdx-elegir").addEventListener("toggle", function () { invalidar(); sumaElegidas(); });
    d.addEventListener("click", function (e) { if (e.target === d) cerrar(); });
    document.addEventListener("keydown", function (e) { if (e.key === "Escape" && d.style.display === "flex") cerrar(); });
  }

  function aviso(tipo, texto) {
    var a = $("cdx-aviso");
    a.className = "cdx-aviso" + (tipo ? " " + tipo : "");
    a.textContent = texto || "";
  }
  function invalidar() { previa = null; $("cdx-crear").disabled = true; $("cdx-prev").style.display = "none"; aviso("", ""); }
  function declara() { var c = $("cdx-chk-perdida"); return !!(c && c.checked); }

  // ── Tanda 44: «Confirmar la deuda sin cambios» ───────────────────────────
  function confirma() { var c = $("cdx-chk-conf"); return !!(c && c.checked && !c.disabled); }
  function pintarConfirma() {
    var c = $("cdx-chk-conf"), lbl = $("cdx-conf-lbl"), nota = $("cdx-conf-nota");
    var disp = !!(cfg && cfg.confirmatoria_disponible);
    var ley = (cfg && cfg.leyenda_confirmatoria) || "Deuda confirmada sin cambios";
    c.checked = false; c.disabled = !disp;
    lbl.className = "cdx-chk" + (disp ? "" : " off");
    nota.innerHTML = disp
      ? "Si la deuda exigible ya es la correcta: el acta no toca ninguna deuda y queda la leyenda «" + esc(ley) +
        "». Exige " + ((cfg && cfg.firmas_confirmatoria) || 2) + " firmas de personas y roles distintos."
      : "<span style='color:#fca5a5'>No disponible: " + esc((cfg && cfg.confirmatoria_motivo) || "—") + "</span>";
    $("cdx-monto").disabled = false;
  }
  function alCambiarConfirma() {
    invalidar();
    var on = confirma();
    var m = $("cdx-monto");
    if (on) { m.value = base ? base.deuda_total : ""; m.disabled = true; $("cdx-elegir").open = false; }
    else { m.disabled = false; }
    $("cdx-elegir").style.display = (on || declara()) ? "none" : "";
    var cp = $("cdx-chk-perdida");
    if (cp) { if (on) cp.checked = false; cp.disabled = on || !(plan && plan.puede_declarar); }
    $("cdx-ver").disabled = on ? false : !!(plan && !declara());
    $("cdx-firmas").textContent = on ? ((cfg && cfg.firmas_confirmatoria) || 2) : (cfg ? cfg.firmas_requeridas : "—");
    $("cdx-regla").textContent = on
      ? ((cfg && cfg.leyenda_confirmatoria) || "Deuda confirmada sin cambios") + ": el acta no toca ninguna deuda; deja constancia firmada de que la deuda exigible es la correcta."
      : ((base && base.regla) || "");
  }
  function verPreviaConfirma() {
    aviso("", "");
    pedir(API + "/preview", { method: "POST", headers: { "Content-Type": "application/json" },
                              body: JSON.stringify({ colegiado_id: col.id, confirmatoria: true }) })
      .then(function (res) {
        if (!res.ok) { invalidar(); aviso("err", res.j.detail || "No se pudo calcular la vista previa."); return; }
        previa = res.j; previa._lineas = null;
        if (!previa.confirmatoria_disponible) { invalidar(); aviso("err", previa.confirmatoria_motivo || "No disponible."); return; }
        var filas = (previa.deudas || []).map(function (d) {
          return "<tr><td>" + esc(d.concepto || "") + (d.periodo ? ' <span style="color:#8b8d97">' + esc(d.periodo) + "</span>" : "") + "</td>" +
            "<td>Sin cambios</td><td style='color:#86efac;font-size:11.5px'>" + esc(d.por_que || "") + "</td>" +
            "<td class='cdx-num'>" + soles(d.saldo_antes) + "</td><td class='cdx-num'>" + soles(d.saldo_despues) + "</td></tr>";
        }).join("");
        $("cdx-prev").innerHTML =
          "<div class='cdx-regla' style='margin:0;border-radius:0;border-width:0 0 1px 0;color:#86efac'>" + esc(previa.leyenda || "") + "</div>" +
          "<table><thead><tr><th>Deuda</th><th>Qué pasa</th><th>Por qué</th><th class='cdx-num'>Saldo hoy</th><th class='cdx-num'>Queda</th></tr></thead><tbody>" +
          (filas || "<tr><td colspan='5' style='color:#8b8d97'>Sin deudas exigibles: se confirma deuda S/ 0.00.</td></tr>") + "</tbody></table>" +
          "<div class='cdx-res'>Deuda exigible: <b>" + soles(previa.deuda_actual) + "</b> → <b>" + soles(previa.deuda_despues) + "</b> (sin cambios)" +
          (Number(previa.por_vencer) > 0 ? " · <span style='color:#fcd34d'>Por vencer " + soles(previa.por_vencer) + " aparte</span>" : "") +
          "<br><span style='color:#8b8d97'>No se toca ninguna deuda, pago ni comprobante. El acta se ejecuta cuando firmen " +
          previa.firmas_requeridas + " personas de roles distintos; tu firma es la primera. Si alguna de estas deudas cambia antes, el acta no se ejecuta.</span></div>" +
          "<div class='cdx-cond'><b>Condición:</b> " + esc(cond(previa.condicion_despues)) + " (sin cambio)</div>";
        $("cdx-prev").style.display = "block";
        $("cdx-crear").disabled = false;
      });
  }

  // Tanda 31: resumen del plan activo + casilla explícita para declarar su pérdida en la misma acta.
  function pintarPlan(p) {
    var box = $("cdx-plan");
    plan = p || null;
    if (!plan) { box.style.display = "none"; box.innerHTML = ""; return; }
    var r = plan.resumen || {};
    var puede = !!plan.puede_declarar;
    var tabla = plan.resumen
      ? "<table>" +
        "<tr><td>Total del plan</td><td class='cdx-num'>" + soles(r.total_plan) + "</td></tr>" +
        "<tr><td>Cuotas pagadas (no se tocan)</td><td class='cdx-num'>" + r.cuotas_pagadas + " de " + r.cuotas_total + " · " + soles(r.monto_cuotas_pagadas) + "</td></tr>" +
        "<tr><td>Cuotas pendientes</td><td class='cdx-num'>" + r.cuotas_pendientes + " (" + r.cuotas_vencidas + " vencidas) · " + soles(r.monto_pendiente) + "</td></tr>" +
        "<tr><td>Ya pagado al plan</td><td class='cdx-num'>" + soles(r.ya_pagado) + "</td></tr>" +
        "<tr><td>Deuda nueva «Saldo por pérdida»</td><td class='cdx-num'>" + soles(r.deuda_nueva) + "</td></tr></table>"
      : "";
    box.innerHTML =
      "<h4>Plan de fraccionamiento activo" + (plan.numero ? " · " + esc(plan.numero) : "") + "</h4>" + tabla +
      "<label class='cdx-chk" + (puede ? "" : " off") + "'><input type='checkbox' id='cdx-chk-perdida'" + (puede ? "" : " disabled") + "> " +
      "<span>Declarar perdido el plan " + esc(plan.numero || "") + " como parte de esta conciliación</span></label>" +
      "<div class='cdx-nota'><b style='color:#e8e8ed'>Este Colegio exige " + (plan.firmas_requeridas || "—") + " firma" +
        (plan.firmas_requeridas === 1 ? "" : "s") + "</b> para declarar la pérdida" +
        (plan.firmas_requeridas > 1 ? " (personas y roles distintos)" : " (se aplica al crear el acta)") +
        (plan.firmas_registro && plan.firmas_registro.cambiado_por
          ? " · fijado por " + esc(plan.firmas_registro.cambiado_por) + (plan.firmas_registro.cambiado_en ? " el " + esc(String(plan.firmas_registro.cambiado_en).slice(0, 10)) : "")
          : " · valor por defecto") + " (Parámetros › Conciliación).</div>" +
      (puede
        ? "<div class='cdx-nota'>Al completarse las firmas se declara la pérdida y se fija la deuda, en un solo paso. Lo pagado no se toca; la condición la decide el sistema después del ajuste.</div>"
        : "<div class='cdx-nota' style='color:#fca5a5'>No disponible: " + esc((plan.motivos || []).join(" · ")) + "</div>") +
      ((plan.advertencias || []).length ? "<div class='cdx-nota' style='color:#fcd34d'>" + esc(plan.advertencias.join(" · ")) + "</div>" : "");
    box.style.display = "block";
    var chk = $("cdx-chk-perdida");
    chk.onchange = function () {
      invalidar(); $("cdx-ver").disabled = !chk.checked;
      $("cdx-elegir").style.display = chk.checked ? "none" : "";   // con la pérdida, solo la regla automática
      if (chk.checked) { $("cdx-elegir").open = false; $("cdx-monto").focus(); }
    };
    $("cdx-ver").disabled = true;
  }
  function cerrar() { $("cdx-fondo").style.display = "none"; }

  // ── Tanda 36: «Elegir líneas» ────────────────────────────────────────────
  function porLineas() { var d = $("cdx-elegir"); return !!(d && d.open && !declara()); }
  function pintarElegir() {
    var cuerpo = $("cdx-elegir-cuerpo");
    var ls = (base && base.lineas) || [];
    if (!ls.length) { cuerpo.innerHTML = "<div class='cdx-suma'>No hay deudas exigibles con saldo.</div>"; return; }
    cuerpo.innerHTML =
      "<table><thead><tr><th></th><th>Deuda</th><th class='cdx-num'>Saldo</th><th class='cdx-num'>Queda S/</th></tr></thead><tbody>" +
      ls.map(function (l) {
        return "<tr><td><input type='checkbox' data-l='" + l.deuda_id + "' aria-label='Elegir " + esc(l.concepto) + "'></td>" +
          "<td>" + esc(l.concepto) + (l.periodo ? " <span style='color:#8b8d97'>" + esc(l.periodo) + "</span>" : "") + "</td>" +
          "<td class='cdx-num'>" + soles(l.saldo) + "</td>" +
          "<td class='cdx-num'><input type='number' min='0' max='" + l.saldo + "' step='0.01' data-q='" + l.deuda_id + "' value='" + l.saldo + "' disabled aria-label='Queda'></td></tr>";
      }).join("") + "</tbody></table>" +
      ((base.por_vencer_detalle || []).length
        ? "<div class='cdx-suma' style='color:#6b6d77'>Por vencer (no se pueden elegir): " +
          base.por_vencer_detalle.map(function (p) { return esc(p.concepto) + " " + soles(p.saldo); }).join(" · ") + "</div>"
        : "") +
      "<div class='cdx-suma' id='cdx-suma'></div>";
    Array.prototype.forEach.call(cuerpo.querySelectorAll("input[data-l]"), function (c) {
      c.onchange = function () {
        var q = cuerpo.querySelector("input[data-q='" + c.getAttribute("data-l") + "']");
        q.disabled = !c.checked; q.value = c.checked ? 0 : q.max;
        invalidar(); sumaElegidas();
      };
    });
    Array.prototype.forEach.call(cuerpo.querySelectorAll("input[data-q]"), function (q) { q.oninput = function () { invalidar(); sumaElegidas(); }; });
    sumaElegidas();
  }
  function elegidas() {
    var out = [];
    Array.prototype.forEach.call(document.querySelectorAll("#cdx-elegir-cuerpo input[data-l]"), function (c) {
      if (!c.checked) return;
      var q = document.querySelector("#cdx-elegir-cuerpo input[data-q='" + c.getAttribute("data-l") + "']");
      out.push({ deuda_id: parseInt(c.getAttribute("data-l"), 10), queda: parseFloat(q.value || "0") || 0 });
    });
    return out;
  }
  // El monto escrito solo GUÍA: dice cuánto falta o sobra con las líneas elegidas; nunca decide.
  function sumaElegidas() {
    var el = $("cdx-suma");
    if (!el || !base) return;
    var rebaja = 0;
    elegidas().forEach(function (e) {
      var l = (base.lineas || []).filter(function (x) { return x.deuda_id === e.deuda_id; })[0];
      if (l) rebaja += Math.max(0, l.saldo - e.queda);
    });
    var queda = Math.round((base.deuda_total - rebaja) * 100) / 100;
    var txt = "Con estas líneas la deuda exigible queda en <b>" + soles(queda) + "</b> (baja " + soles(rebaja) + ").";
    var objetivo = parseFloat($("cdx-monto").value);
    if (!isNaN(objetivo)) {
      var dif = Math.round((queda - objetivo) * 100) / 100;
      txt += Math.abs(dif) < 0.005 ? " <span style='color:#6ee7b7'>Coincide con el monto escrito.</span>"
        : " <span style='color:#fcd34d'>Para llegar a " + soles(objetivo) + (dif > 0 ? " faltan " : " sobran ") + soles(Math.abs(dif)) + " (el monto solo es una guía).</span>";
    }
    el.innerHTML = txt;
  }

  function pedir(url, opciones) {
    return fetch(url, Object.assign({ credentials: "same-origin" }, opciones || {}))
      .then(function (r) {
        return r.json().catch(function () { return {}; }).then(function (j) { return { ok: r.ok, estado: r.status, j: j }; });
      });
  }

  function abrir(c) {
    if (!c || !c.id) return;
    col = c; previa = null;
    estilos(); modal();
    $("cdx-quien").textContent = (c.apellidos_nombres || "") + (c.codigo_matricula ? " · Mat. " + c.codigo_matricula : "");
    $("cdx-monto").value = ""; $("cdx-motivo").value = "";
    $("cdx-prev").style.display = "none"; $("cdx-crear").disabled = true; aviso("", "");
    $("cdx-actual").textContent = "…"; $("cdx-porvencer").textContent = "…"; $("cdx-cond").textContent = cond(c.condicion);
    base = null; $("cdx-regla").textContent = ""; $("cdx-elegir").open = false; $("cdx-elegir").style.display = "";
    $("cdx-elegir-cuerpo").innerHTML = "";
    $("cdx-firmas").textContent = cfg ? cfg.firmas_requeridas : "—";
    $("cdx-ver").disabled = false;
    pintarPlan(null);
    pintarConfirma();                                           // tanda 44
    $("cdx-fondo").style.display = "flex";
    pedir(API + "/deuda/" + c.id).then(function (res) {
      if (!res.ok) { aviso("err", res.j.detail || "No se pudo leer la deuda."); return; }
      base = res.j;
      $("cdx-actual").textContent = soles(res.j.deuda_total);
      $("cdx-porvencer").textContent = soles(res.j.por_vencer);
      $("cdx-regla").textContent = res.j.regla || "";
      $("cdx-cond").textContent = cond(res.j.condicion);
      pintarElegir();
      if (res.j.tiene_plan_activo) {
        pintarPlan(res.j.plan);
      } else { $("cdx-monto").focus(); }
    });
  }

  function verPrevia() {
    if (confirma()) { verPreviaConfirma(); return; }          // tanda 44
    var lineasModo = porLineas();
    var monto = parseFloat($("cdx-monto").value);
    var cuerpo = { colegiado_id: col.id, declarar_perdida: declara() };
    if (lineasModo) {
      var el = elegidas();
      if (!el.length) { aviso("err", "Marca al menos una línea en «Elegir líneas» (o ciérralo y escribe el monto)."); return; }
      cuerpo.lineas = el;
      if (!isNaN(monto)) cuerpo.monto_fijado = monto;      // solo guía
    } else {
      if (isNaN(monto) || monto < 0) { aviso("err", "Escribe la deuda exigible que debe quedar (0 o más), o usa «Elegir líneas»."); return; }
      cuerpo.monto_fijado = monto;
    }
    aviso("", "");
    if (plan && !declara()) { aviso("err", "Marca «Declarar perdido el plan» para conciliar con plan activo."); return; }
    pedir(API + "/preview", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(cuerpo) })
      .then(function (res) {
        if (!res.ok) { invalidar(); aviso("err", res.j.detail || "No se pudo calcular la vista previa."); return; }
        previa = res.j;
        previa._lineas = cuerpo.lineas || null;
        var filas = (previa.deudas || []).map(function (d) {
          var accion = d.accion === "anulada" ? "Se anula" : d.accion === "saldo_reducido" ? "Se reduce el saldo" : "Se crea";
          return "<tr><td>" + esc(d.concepto || "") + (d.periodo ? ' <span style="color:#8b8d97">' + esc(d.periodo) + "</span>" : "") + "</td>" +
            "<td>" + accion + "</td><td style='color:#a5b4fc;font-size:11.5px'>" + esc(d.por_que || "") + "</td>" +
            "<td class='cdx-num'>" + soles(d.saldo_antes) + "</td><td class='cdx-num'>" + soles(d.saldo_despues) + "</td></tr>";
        }).join("");
        var pv = (previa.por_vencer_detalle || []).map(function (p) {
          return "<tr class='cdx-pv'><td>" + esc(p.concepto) + (p.periodo ? " " + esc(p.periodo) : "") + "</td><td>No se toca</td>" +
            "<td style='font-size:11.5px'>Por vencer: no entra en la conciliación</td><td class='cdx-num'>" + soles(p.saldo) + "</td><td class='cdx-num'>" + soles(p.saldo) + "</td></tr>";
        }).join("");
        var cambio = previa.cambia_condicion
          ? "<b style='color:#fcd34d'>" + esc(cond(previa.condicion_antes)) + " → " + esc(cond(previa.condicion_despues)) + "</b>"
          : esc(cond(previa.condicion_despues)) + " (sin cambio)";
        var ex = previa.explicacion_condicion || {};
        var bloqueCond = "<div class='cdx-cond'><b>Condición:</b> " + cambio +
          ((ex.texto || []).length ? "<br>" + ex.texto.map(esc).join("<br>") : "") +
          ((ex.avisos || []).length ? "<br>" + ex.avisos.map(function (a) { return "<span class='av'>⚠ " + esc(a) + "</span>"; }).join("<br>") : "") +
          "</div>";
        $("cdx-prev").innerHTML =
          "<div class='cdx-regla' style='margin:0;border-radius:0;border-width:0 0 1px 0'>" + esc(previa.regla || "") + "</div>" +
          "<table><thead><tr><th>Deuda</th><th>Qué pasa</th><th>Por qué</th><th class='cdx-num'>Saldo hoy</th><th class='cdx-num'>Queda</th></tr></thead><tbody>" +
          (filas || "<tr><td colspan='5' style='color:#8b8d97'>Sin deudas que tocar.</td></tr>") + pv + "</tbody></table>" +
          (previa.declara_perdida
            ? "<div class='cdx-res' style='border-bottom:1px solid rgba(255,255,255,.06)'>1) Pérdida del plan: deuda exigible con plan <b>" + soles(previa.deuda_actual) +
              "</b> → tras la pérdida <b>" + soles(previa.deuda_tras_perdida) + "</b><br>2) El acta fija la deuda sobre ese monto:</div>"
            : "") +
          "<div class='cdx-res'>Deuda exigible: <b>" + soles(previa.declara_perdida ? previa.deuda_tras_perdida : previa.deuda_actual) + "</b> → <b>" + soles(previa.deuda_despues) + "</b> (" +
          (previa.sentido === "baja" ? "baja " : "sube ") + soles(Math.abs(previa.diferencia)) + ")" +
          (Number(previa.por_vencer) > 0 ? " · <span style='color:#fcd34d'>Por vencer " + soles(previa.por_vencer) + " aparte, sin tocar</span>" : "") +
          "<br><span style='color:#8b8d97'>Se firman exactamente estas líneas. No se toca ningún pago ni comprobante. " +
          (previa.firmas_requeridas > 1
            ? "El ajuste se aplica cuando firmen " + previa.firmas_requeridas + " personas de roles distintos; tu firma es la primera. Si alguna de estas líneas cambia antes, el acta no se ejecuta."
            : "Con una sola firma requerida, el ajuste se aplica al crear el acta.") + "</span></div>" + bloqueCond;
        $("cdx-prev").style.display = "block";
        $("cdx-crear").disabled = false;
      });
  }

  function crear() {
    if (!previa) return;
    var motivo = $("cdx-motivo").value.trim();
    if (motivo.length < 10) { aviso("err", "Escribe el motivo (mínimo 10 caracteres)."); $("cdx-motivo").focus(); return; }
    var btn = $("cdx-crear"); btn.disabled = true;
    pedir(API + "/actas", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ colegiado_id: col.id, monto_fijado: previa._lineas ? null : previa.monto_fijado, motivo: motivo,
                             declarar_perdida: !!previa.declara_perdida,
                             fraccionamiento_id: previa.declara_perdida && plan ? plan.fraccionamiento_id : null,
                             lineas: previa._lineas, huella: previa.huella,
                             confirmatoria: !!previa.confirmatoria })
    }).then(function (res) {
      if (!res.ok) { btn.disabled = false; aviso("err", res.j.detail || "No se pudo crear el acta."); return; }
      aviso(res.j.estado === "desactualizada" ? "warn" : "ok", res.j.mensaje || "Acta creada.");
      $("cdx-ver").disabled = true;
      if (res.j.estado === "ejecutada") {
        // refrescar la ficha si la pantalla lo permite
        try { if (typeof window.cargarDeudas === "function") window.cargarDeudas(col.id); } catch (e) { /* sin ficha que refrescar */ }
        try { if (typeof window.actualizarBadgeColegiado === "function" && res.j.condicion_despues) window.actualizarBadgeColegiado(res.j.condicion_despues, col.habilidad_vence); } catch (e) { /* idem */ }
      }
    }).catch(function () { btn.disabled = false; aviso("err", "Error de red. Intenta de nuevo."); });
  }

  // Muestra el botón solo si el servidor dice que este usuario es firmante.
  function iniciar() {
    pedir(API + "/config").then(function (res) {
      if (!res.ok || !res.j.puedo_firmar) return;
      cfg = res.j;
      estilos();
      var b = $("btnConciliarDeuda");
      if (b) {
        b.classList.add("cdx-btn"); b.style.display = "inline-block";
        b.onclick = function () { abrir(window.ConciliarDeuda.colegiado()); };
      }
      var l = $("linkActasConciliacion");
      if (l) l.style.display = "inline-block";
    }).catch(function () { /* sin permiso o sin red: el botón queda oculto */ });
  }

  window.ConciliarDeuda = {
    abrir: abrir,
    // la pantalla anfitriona puede redefinir de dónde sale el colegiado
    colegiado: function () { try { return colegiadoActual; } catch (e) { return null; } } // eslint-disable-line no-undef
  };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", iniciar); else iniciar();
})();
