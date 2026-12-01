/* Tanda 40 — indicador «Actas por firmar (N)» (solo pantalla; sin cambios en el servidor).
   Lee GET /api/conciliacion-deuda/config, el MISMO contador que ya usan el panel del Decano y el inicio de
   Administración: pendientes_mi_firma = actas pendientes que ESTA persona puede firmar ahora (no firmó y su rol
   aún no firmó). Solo para roles firmantes (puedo_firmar); sote nunca. Sin mensajes externos.
     · Caja:       <a id="actasPorFirmar"> en la cabecera (oculto si N = 0 o si el rol no firma).
     · Secretaría: el enlace existente #linkActasConciliacion pasa a «Actas por firmar (N)» cuando N > 0.
   Se refresca al volver a la pestaña y cada 5 minutos. */
(function () {
  "use strict";
  var CINCO_MIN = 5 * 60 * 1000;

  function pintar(n) {
    var txt = "Actas por firmar (" + n + ")";
    var titulo = n === 1 ? "Hay 1 acta esperando tu firma" : "Hay " + n + " actas esperando tu firma";
    var caja = document.getElementById("actasPorFirmar");
    if (caja) {
      if (n > 0) {
        caja.textContent = "✍ " + txt;
        caja.title = titulo;
        caja.style.display = "inline-flex";
      } else {
        caja.style.display = "none";
      }
    }
    var sec = document.getElementById("linkActasConciliacion");
    if (sec) {
      if (n > 0) {
        sec.textContent = txt;
        sec.title = titulo;
        sec.style.display = "inline-block";
        sec.style.color = "#fbbf24";
        sec.style.borderColor = "rgba(251,191,36,.55)";
        sec.style.fontWeight = "700";
      } else {
        sec.textContent = "Actas";                 // como antes (conciliar-deuda.js decide si se ve)
        sec.title = "Actas pendientes de firma";
        sec.style.color = "";
        sec.style.borderColor = "";
        sec.style.fontWeight = "";
      }
    }
  }

  function consultar() {
    if (!document.getElementById("actasPorFirmar") && !document.getElementById("linkActasConciliacion")) return;
    fetch("/api/conciliacion-deuda/config", { credentials: "same-origin" })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) {
        if (!d || !d.puedo_firmar) { pintar(0); return; }
        pintar(parseInt(d.pendientes_mi_firma, 10) || 0);
      })
      .catch(function () { /* sin red o sin sesión: el indicador queda como estaba */ });
  }

  function iniciar() {
    consultar();
    setInterval(consultar, CINCO_MIN);
    document.addEventListener("visibilitychange", function () {
      if (document.visibilityState === "visible") consultar();
    });
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", iniciar);
  else iniciar();

  window.ActasPorFirmar = { refrescar: consultar };
})();
