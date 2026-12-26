"""Actualiza los precios diarios de AL30 y GD30 (pesos, MEP y cable) desde Open BYMA Data.

Corre en GitHub Actions de lunes a viernes. Cada corrida vuelve a bajar toda la serie
desde el 1/1/2025, así que si un día falla, se completa solo al día siguiente.

Guarda data/series.json: una fila por rueda
  {fecha, al30, al30d, al30c, gd30, gd30d, gd30c}   (precios de cierre a 24 hs, cada 100 VN)
  + may: cierre del dólar mayorista spot de A3 Mercados (USMEP contado), para la brecha con el oficial
  + bna / bnac: dólar billete del Banco Nación, venta y compra
La página calcula MEP = pesos / D, cable = pesos / C y canje = cable / MEP - 1.
"""

import datetime as dt
import json
import re
import statistics
import sys
import time
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
import urllib3

TZ = ZoneInfo("America/Argentina/Buenos_Aires")
DATA = Path(__file__).resolve().parent.parent / "data"
DESDE = dt.date(2025, 1, 1)
BYMA = "https://open.bymadata.com.ar/vanoms-be-core/rest/api/bymadata/free"
UA = {"User-Agent": "Mozilla/5.0 (dolar-mep-ccl)", "Accept": "application/json"}
BONOS = ["al30", "gd30"]
ESPECIES = [f"{b}{s}" for b in BONOS for s in ("", "d", "c")]
A3_HIST = "https://api.marketdata.mae.com.ar/api/mercado/titulo/historicoforex"
A3_HDR = {**UA, "Origin": "https://marketdata.mae.com.ar", "Referer": "https://marketdata.mae.com.ar/forex/historico"}
BNA = "https://www.bna.com.ar"
UA_WEB = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130 Safari/537.36",
          "Accept-Language": "es-AR,es;q=0.9"}

urllib3.disable_warnings()  # el certificado de BYMA suele venir con la cadena incompleta
mensajes = []


def log(msg):
    print(msg, flush=True)
    mensajes.append(msg)


def pedir(metodo, url, intentos=5, **kw):
    """HTTP con reintentos: BYMA responde 400 al azar cuando está cargado."""
    ultimo = None
    for i in range(intentos):
        try:
            r = requests.request(metodo, url, headers=UA, timeout=40, verify=False, **kw)
            if r.status_code in (400, 408, 429) or r.status_code >= 500:
                ultimo = f"HTTP {r.status_code}"
            else:
                r.raise_for_status()
                return r
        except requests.RequestException as e:
            ultimo = str(e)
        time.sleep(3 * (i + 1))
    raise RuntimeError(f"{url}: {ultimo}")


def historia(especie, hoy):
    desde = int(dt.datetime.combine(DESDE, dt.time(0, 0), TZ).timestamp())
    hasta = int(dt.datetime.combine(hoy, dt.time(23, 59), TZ).timestamp())
    r = pedir("GET", f"{BYMA}/chart/historical-series/history",
              params={"symbol": f"{especie.upper()} 24HS", "resolution": "D", "from": desde, "to": hasta})
    js = r.json()
    if js.get("s") != "ok" or not js.get("t"):
        raise RuntimeError(f"{especie.upper()}: respuesta sin datos ({str(js)[:200]})")
    return {dt.datetime.fromtimestamp(t, TZ).date().isoformat(): float(c)
            for t, c in zip(js["t"], js["c"]) if c and float(c) > 0}


def panel_hoy():
    """Foto del panel de títulos públicos a 24 hs (solo da el día). BYMA lo devuelve en varias páginas."""
    out, pagina, paginas = {}, 1, 1
    while pagina <= paginas and len(out) < len(ESPECIES):
        body = {"excludeZeroPxAndQty": True, "T1": True, "T0": False, "Content-Type": "application/json",
                "page_number": pagina}
        js = pedir("POST", f"{BYMA}/public-bonds", json=body).json()
        if isinstance(js, dict):
            paginas = int((js.get("content") or {}).get("page_count") or 1)
            regs = js.get("data") or []
        else:
            regs = js
        for reg in regs or []:
            low = {k.lower(): v for k, v in reg.items()}
            sim = str(low.get("symbol", "")).lower()
            plazo = str(low.get("settlementtype", low.get("settlement", "")))
            if sim in ESPECIES and plazo in ("2", "24HS", "24hs"):
                p = low.get("closingprice") or low.get("trade")
                if p and float(p) > 0:
                    out[sim] = float(p)
        pagina += 1
    return out


def a3_mayorista(hoy):
    """Cierre diario del dólar mayorista spot en A3 (USMEP, contado 000, segmento mayorista): {fecha: precio}."""
    out, d = {}, DESDE
    while d <= hoy:
        h = min(hoy, d + dt.timedelta(days=119))   # la API acepta tramos de hasta ~180 días
        q = json.dumps({"fechaDesde": d.isoformat(), "fechaHasta": h.isoformat(), "codigoSegmento": "NoValue"})
        r = requests.get(A3_HIST, params={"oTitulo": q}, headers=A3_HDR, timeout=40)
        r.raise_for_status()
        for dia in r.json() or []:
            fecha = str(dia.get("fecha", ""))[:10]
            for x in dia.get("details") or []:
                if x.get("ticker") == "USMEP" and x.get("segmento") == "Mayorista" and str(x.get("plazo")) == "000":
                    p = x.get("precioCierre") or x.get("ultimo")
                    if fecha and p:
                        out[fecha] = float(p)
        d = h + dt.timedelta(days=1)
    return out


def bna_historico(fecha):
    """Dólar billete del BNA (compra y venta) de los días que el BNA lista alrededor de esa fecha (día anterior, el día y el siguiente)."""
    r = requests.get(f"{BNA}/Cotizador/HistoricoPrincipales", headers=UA_WEB, timeout=20,
                     params={"id": "billetes", "fecha": f"{fecha.day}/{fecha.month}/{fecha.year}", "idMoneda": "22"})
    r.raise_for_status()
    num = lambda x: float(x.replace(".", "").replace(",", ".")) if "," in x else float(x)
    out = []
    for c, v, f in re.findall(r"Dolar U\.?S\.?A\s*</td>\s*<td[^>]*>\s*([\d.,]+)\s*</td>\s*<td[^>]*>\s*([\d.,]+)\s*</td>\s*<td[^>]*>\s*(\d{1,2}/\d{1,2}/\d{4})", r.text):
        d, m, a = (int(x) for x in f.split("/"))
        out.append({"fecha": f"{a:04d}-{m:02d}-{d:02d}", "compra": num(c), "venta": num(v)})
    return out


def completar_bna(por_fecha):
    """Agrega a cada rueda la cotización del billete del BNA (bna = venta, bnac = compra). Solo consulta las que faltan."""
    faltan = sorted(f for f, fila in por_fecha.items() if fila.get("bna") is None)
    vistas, consultas, errores = set(), 0, 0
    for f in faltan:
        if f in vistas:
            continue
        try:
            filas = bna_historico(dt.date.fromisoformat(f) + dt.timedelta(days=1))   # trae f, f+1 y f+2
            errores = 0
        except Exception as e:
            errores += 1
            if errores >= 5:
                raise RuntimeError(f"el BNA no responde ({e})")
            continue
        consultas += 1
        vistas.add(f)
        for x in filas:
            vistas.add(x["fecha"])
            if x["fecha"] in por_fecha:
                por_fecha[x["fecha"]]["bna"] = x["venta"]
                por_fecha[x["fecha"]]["bnac"] = x["compra"]
        time.sleep(0.2)
    return consultas


def limpiar(filas):
    """Descarta precios D o C que dan un MEP o cable fuera de línea (más de 8% contra la mediana de ±5 ruedas)."""
    for b in BONOS:
        for s, nombre in (("d", "MEP"), ("c", "cable")):
            idx = [i for i, f in enumerate(filas) if f.get(b) and f.get(b + s)]
            tc = {i: filas[i][b] / filas[i][b + s] for i in idx}
            for k, i in enumerate(idx):
                vecinos = [tc[j] for j in idx[max(0, k - 5):k + 6] if j != i]
                if len(vecinos) >= 4:
                    med = statistics.median(vecinos)
                    if abs(tc[i] / med - 1) > 0.08:
                        log(f"{filas[i]['fecha']}: {nombre} {b.upper()} fuera de línea ({tc[i]:.0f} vs {med:.0f}), se descarta.")
                        filas[i][b + s] = None
    return filas


def main():
    hoy = dt.datetime.now(TZ).date()
    if hoy.weekday() >= 5 and "--forzar" not in sys.argv:
        print("Fin de semana: no hay rueda.")
        return

    previo = json.loads((DATA / "series.json").read_text(encoding="utf-8"))
    por_fecha = {f["fecha"]: dict(f) for f in previo}
    estado = {}

    for esp in ESPECIES:
        try:
            serie = historia(esp, hoy)
            for fecha, precio in serie.items():
                por_fecha.setdefault(fecha, {"fecha": fecha})[esp] = precio
            estado[esp] = "ok"
            print(f"{esp.upper()}: {len(serie)} ruedas, última {max(serie)}")
        except Exception as e:
            estado[esp] = "error"
            log(f"{esp.upper()} (histórico): {e}")

    # BYMA carga el cierre del día en su histórico recién a la noche. Si hoy es día hábil y al histórico
    # le falta la rueda de hoy (o alguna especie falló), se completa con el panel. Al día siguiente el
    # histórico la reemplaza con el dato oficial.
    # Solo después del cierre (17 hs): antes, el panel tiene precios de una rueda en curso, no un cierre.
    cerrado = dt.datetime.now(TZ).time() >= dt.time(17, 0)
    falta_hoy = cerrado and hoy.weekday() < 5 and any(por_fecha.get(hoy.isoformat(), {}).get(e) is None for e in ESPECIES)
    if falta_hoy or any(v == "error" for v in estado.values()):
        try:
            hoy_px = panel_hoy()
            previas = [f for f in sorted(por_fecha) if f < hoy.isoformat()]
            anterior = por_fecha[previas[-1]] if previas else {}
            # Feriado: el panel viene vacío o con los precios de la rueda anterior sin cambios; no se agrega nada.
            if not hoy_px or all(anterior.get(e) == p for e, p in hoy_px.items()):
                print("Panel igual a la rueda anterior: parece feriado, no se agrega el día.")
            else:
                fila = por_fecha.setdefault(hoy.isoformat(), {"fecha": hoy.isoformat()})
                for esp, p in hoy_px.items():
                    if fila.get(esp) is None:
                        fila[esp] = p
                        if estado.get(esp) == "error":
                            estado[esp] = "panel"
                print(f"Panel del día: {hoy_px}")
        except Exception as e:
            log(f"Panel del día: {e}")

    try:
        may = a3_mayorista(hoy)
        for fecha, precio in may.items():
            if fecha in por_fecha:      # solo ruedas que también tienen bonos
                por_fecha[fecha]["may"] = precio
        estado["mayorista"] = "ok"
        print(f"Mayorista A3: {len(may)} ruedas, última {max(may) if may else '-'}")
    except Exception as e:
        estado["mayorista"] = "error"
        log(f"Mayorista A3: {e}")

    try:
        n = completar_bna({f: x for f, x in por_fecha.items() if f >= DESDE.isoformat()})
        estado["bna"] = "ok"
        print(f"BNA: {n} consultas al histórico")
    except Exception as e:
        estado["bna"] = "error"
        log(f"BNA: {e}")

    filas = [por_fecha[f] for f in sorted(por_fecha) if f >= DESDE.isoformat()]
    for f in filas:
        for esp in ESPECIES + ["may", "bna", "bnac"]:
            f.setdefault(esp, None)
    filas = limpiar(filas)
    # un día sin ningún precio de bonos (feriado) no es una rueda: no se guarda
    vacias = [f["fecha"] for f in filas if not any(f.get(e) for e in ESPECIES)]
    if vacias:
        log(f"Días sin precios de bonos (feriados), se sacan: {', '.join(vacias)}")
        filas = [f for f in filas if f["fecha"] not in vacias]

    (DATA / "series.json").write_text(json.dumps(filas, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    (DATA / "status.json").write_text(json.dumps({
        "actualizado": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "ultimaRueda": filas[-1]["fecha"] if filas else None,
        "fuentes": estado,
        "mensajes": mensajes,
    }, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print("Estado:", estado)


if __name__ == "__main__":
    main()
