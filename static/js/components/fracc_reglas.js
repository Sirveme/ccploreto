/* Tanda 28 — Reglas del fraccionamiento en pantalla: UN SOLO CÓDIGO para Caja y Secretaría.
   Todo sale de los Parámetros (GET /api/admin/parametros/fraccionamiento?solo_valores=1) que cada página ya carga:
   aquí solo están los valores de respaldo si un parámetro no llega. Se carga desde partials/condiciones_fracc.html.

   FraccReglas.limitar(input, saldo, P)   tope del selector = máximo de cuotas, y la cuota mínima solo si de verdad
                                          lo reduce; si el valor marcado pasa el tope, baja al tope. Devuelve el tope.
   FraccReglas.inicialMinima(total, P)    % del parámetro (fórmula congelada: ceil) y piso en soles, sin pasar del total.
   FraccReglas.bloquea(P)                 «Rechazar inicial menor a la mínima».
   FraccReglas.htmlNoIncluye(lista, esc, soles)   «No incluye: … (motivo)».
*/
(function () {
    'use strict';
    function num(P, k, def) { const v = P && P[k] != null ? Number(P[k]) : NaN; return isNaN(v) ? def : v; }
    function maxCuotas(P) { const v = num(P, 'max_cuotas', 12); return v > 0 ? v : 12; }
    function minCuotas(P) { return Math.min(2, Math.max(1, maxCuotas(P))); }   // 2, salvo que el máximo fijado sea 1
    function cuotaMinima(P) { return num(P, 'cuota_minima', 100); }
    function montoMinimo(P) { return num(P, 'monto_minimo', 250); }
    function pct(P) { return num(P, 'cuota_inicial_pct', 20); }
    function bloquea(P) { return !!P && P.inicial_minima_bloquea === true; }
    function inicialMinima(total, P) {
        total = Math.round((+total || 0) * 100) / 100;
        return Math.min(total, Math.max(Math.ceil(total * pct(P) / 100), Math.ceil(num(P, 'cuota_inicial_monto_min', 0))));
    }
    function topeCuotas(saldo, P) {
        const max = maxCuotas(P), m = Math.ceil(cuotaMinima(P));
        if (!(m > 0)) return max;
        return Math.min(max, Math.floor((Math.round((+saldo || 0) * 100) / 100) / m + 1e-9));
    }
    function limitar(input, saldo, P) {
        const k = topeCuotas(saldo, P), mn = minCuotas(P);
        if (input) {
            input.min = String(mn);
            input.max = String(Math.max(mn, k));
            if (k >= mn && (parseInt(input.value, 10) || 0) > k) input.value = String(k);
        }
        return k;
    }
    function txtInicial(P) { return bloquea(P) ? 'Inicial mínima (' + pct(P) + '%)' : 'Inicial sugerida (' + pct(P) + '%, libre)'; }
    const TEXTO_TODAS = 'Se fraccionan todas las deudas pendientes. Desmarca las que no quieras incluir.';
    function htmlNoIncluye(lista, esc, soles) {
        if (!lista || !lista.length) return '';
        esc = esc || (s => String(s == null ? '' : s));
        soles = soles || (v => 'S/ ' + Number(v || 0).toFixed(2));
        return '<div data-fr="no-incluye" style="margin-top:10px;padding:10px 12px;border:1px dashed rgba(249,198,74,.35);' +
            'border-radius:10px;background:rgba(249,198,74,.05);font-size:11px;color:#f9c64a">' +
            '<div style="font-weight:700;margin-bottom:4px">No incluye:</div>' +
            lista.map(d => '<div>• ' + esc(d.concept || d.concepto || 'Deuda') + ' — ' + soles(+d.balance || 0) + ' (' +
                esc(d.motivo_no_fraccionable || d.motivo || 'no fraccionable') + ')</div>').join('') + '</div>';
    }
    window.FraccReglas = { maxCuotas, minCuotas, cuotaMinima, montoMinimo, pct, bloquea, inicialMinima, topeCuotas, limitar,
                           txtInicial, TEXTO_TODAS, htmlNoIncluye };
})();
