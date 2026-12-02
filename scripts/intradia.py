"""Toma precios de AL30 y GD30 (pesos, D y C, a 24 hs) cada 2 minutos durante la rueda.

Fuente: panel gratuito de Open BYMA Data (BYMA lo publica con unos 20 minutos de demora).
Corre dentro de un solo job de GitHub Actions que queda prendido durante la rueda,
porque el cron de GitHub no permite correr cada 2 minutos.

Los datos van a la rama `datos` (no a main), para no llenar main de commits ni
disparar un deploy de GitHub Pages cada 2 minutos. La rama se reescribe con un
único commit en cada toma, así que no crece.

  intradia/AAAA-MM-DD.json   un archivo por rueda (se guardan los últimos 30 días)
  intradia/hoy.json          copia de la última rueda, es lo que lee la página

Cada punto: {"t": "HH:MM" (hora de la toma), "hora": hora de la última operación
que informa BYMA, "al30", "al30d", "al30c", "gd30", "gd30d", "gd30c",
"may": dólar mayorista spot de A3 Mercados en el momento de la toma}.
"""

import datetime as dt
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
import urllib3

TZ = ZoneInfo("America/Argentina/Buenos_Aires")
BYMA = "https://open.bymadata.com.ar/vanoms-be-core/rest/api/bymadata/free"
UA = {"User-Agent": "Mozilla/5.0 (dolar-mep-ccl)", "Accept": "application/json"}
ESPECIES = [f"{b}{s}" for b in ("al30", "gd30") for s in ("", "d", "c")]
A3 = "https://api.marketdata.mae.com.ar/api/mercado/datos/FOR"   # panel de Forex de A3 Mercados (MAE)

INTERVALO = int(os.environ.get("INTERVALO", "120"))      # segundos entre tomas
APERTURA = dt.time(10, 30)     # rueda de bonos en BYMA
APERTURA_MAY = dt.time(10, 0)  # mercado de cambios (mayorista A3)
FIN = dt.time(17, 25)          # la rueda cierra a las 17; con 20' de demora, el cierre llega 17:20
DURACION_MAX = 345 * 60        # GitHub corta los jobs a las 6 h; cortamos antes y se lanza la continuación
DIAS_GUARDADOS = 30
RAMA = "datos"
DIR = Path(os.environ.get("DATOS_DIR", "datos-worktree"))

urllib3.disable_warnings()  # el certificado de BYMA suele venir con la cadena incompleta


def ahora():
    return dt.datetime.now(TZ)


def git(*args, cwd=None, check=True):
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    if check and r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {r.stderr.strip()}")
    return r.stdout.strip()


def preparar_rama():
    """Deja en DIR una copia de trabajo de la rama `datos` (vacía si todavía no existe)."""
    if DIR.exists():
        return
    existe = git("ls-remote", "--heads", "origin", RAMA)
    if existe:
        git("fetch", "--depth", "1", "origin", f"{RAMA}:refs/remotes/origin/{RAMA}")
        git("worktree", "add", "--detach", str(DIR), f"origin/{RAMA}")
    else:
        git("worktree", "add", "--detach", str(DIR), "HEAD")
        git("rm", "-rq", "--ignore-unmatch", ".", cwd=DIR)
        for p in DIR.iterdir():
            if p.name != ".git":
                subprocess.run(["rm", "-rf", str(p)])
    (DIR / "intradia").mkdir(parents=True, exist_ok=True)


def publicar(mensaje):
    """Sube el contenido de DIR como un único commit que reemplaza la rama `datos`."""
    git("add", "-A", cwd=DIR)
    arbol = git("write-tree", cwd=DIR)
    commit = git("commit-tree", arbol, "-m", mensaje, cwd=DIR)
    for intento in range(3):
        r = subprocess.run(["git", "push", "-f", "origin", f"{commit}:refs/heads/{RAMA}"],
                           cwd=DIR, capture_output=True, text=True)
        if r.returncode == 0:
            return True
        print("push falló:", r.stderr.strip(), flush=True)
        time.sleep(5 * (intento + 1))
    return False


def panel():
    """Foto del panel de títulos públicos a 24 hs. Devuelve ({especie: precio}, hora última operación).

    BYMA devuelve el panel en varias páginas (unos 190 bonos cada una): se recorren hasta encontrar
    las seis especies o terminar las páginas.
    """
    precios, horas, pagina, paginas = {}, [], 1, 1
    while pagina <= paginas and len(precios) < len(ESPECIES):
        body = {"excludeZeroPxAndQty": True, "T1": True, "T0": False, "Content-Type": "application/json",
                "page_number": pagina}
        ultimo = None
        for i in range(3):
            try:
                r = requests.post(f"{BYMA}/public-bonds", json=body, headers=UA, timeout=30, verify=False)
                if r.status_code == 200:
                    js = r.json()
                    break
                ultimo = f"HTTP {r.status_code}"
            except (requests.RequestException, ValueError) as e:
                ultimo = str(e)
            time.sleep(4 * (i + 1))
        else:
            if precios:      # ya hay algo de páginas anteriores: se usa lo que hay
                break
            raise RuntimeError(f"página {pagina}: {ultimo}")

        if isinstance(js, dict):
            paginas = int((js.get("content") or {}).get("page_count") or 1)
            regs = js.get("data") or []
        else:
            regs = js
        for reg in regs:
            low = {k.lower(): v for k, v in reg.items()}
            sim = str(low.get("symbol", "")).lower()
            plazo = str(low.get("settlementtype", low.get("settlement", "")))
            if sim not in ESPECIES or plazo not in ("2", "24HS", "24hs"):
                continue
            p = low.get("trade") or low.get("closingprice")  # último operado
            try:
                p = float(p) if p else None
            except (TypeError, ValueError):
                p = None
            if p and p > 0:
                precios[sim] = p
            h = low.get("tradehour") or low.get("tradetime") or low.get("time")
            if h:
                horas.append(str(h)[:8])
        pagina += 1
    return precios, (max(horas) if horas else None)


def mayorista():
    """Último precio del dólar mayorista spot en A3 (USMEP, contado 000, segmento mayorista)."""
    for i in range(3):
        try:
            r = requests.get(A3, headers=UA, timeout=20)
            if r.status_code == 200:
                for reg in r.json() or []:
                    if (str(reg.get("ticker", "")).strip().upper() == "USMEP" and str(reg.get("plazo", "")) == "000"
                            and str(reg.get("codigoSegmento", "")).upper() == "M"):
                        p = reg.get("ultimo") or reg.get("precioCierre")
                        return float(p) if p else None
                return None
        except (requests.RequestException, ValueError):
            pass
        time.sleep(3 * (i + 1))
    return None


def relanzar():
    """Lanza otra corrida de este mismo workflow para seguir la rueda (GitHub corta cada job a las 6 h).
    No depende de los horarios programados de GitHub, que a veces se atrasan horas."""
    tok, repo = os.environ.get("GITHUB_TOKEN"), os.environ.get("GITHUB_REPOSITORY")
    if not tok or not repo:
        return False
    try:
        r = requests.post(f"https://api.github.com/repos/{repo}/actions/workflows/intradia.yml/dispatches",
                          headers={"Authorization": f"Bearer {tok}", "Accept": "application/vnd.github+json"},
                          json={"ref": os.environ.get("GITHUB_REF_NAME", "main")}, timeout=20)
        print("Continuación lanzada." if r.status_code == 204 else f"No se pudo lanzar la continuación: HTTP {r.status_code} {r.text[:200]}", flush=True)
        return r.status_code == 204
    except requests.RequestException as e:
        print("No se pudo lanzar la continuación:", e, flush=True)
        return False


def podar():
    archivos = sorted((DIR / "intradia").glob("20??-??-??.json"))
    for viejo in archivos[:-DIAS_GUARDADOS]:
        viejo.unlink()


def main():
    inicio = time.monotonic()
    hoy = ahora().date()
    forzar = "--forzar" in sys.argv
    if hoy.weekday() >= 5 and not forzar:
        print("Fin de semana: no hay rueda.")
        return
    if ahora().time() >= FIN and not forzar:
        print("La rueda ya terminó.")
        return

    preparar_rama()
    archivo = DIR / "intradia" / f"{hoy.isoformat()}.json"
    dia = json.loads(archivo.read_text(encoding="utf-8")) if archivo.exists() else {"fecha": hoy.isoformat(), "puntos": []}
    dia["intervalo"] = INTERVALO
    dia["demora"] = "~20 min (Open BYMA Data)"

    # Espera la apertura del mercado de cambios (10 hs). Los bonos se consultan desde las 10:30.
    while ahora().time() < APERTURA_MAY and not forzar:
        if time.monotonic() - inicio > DURACION_MAX:
            relanzar()
            return
        time.sleep(min(60, (dt.datetime.combine(hoy, APERTURA_MAY, TZ) - ahora()).total_seconds() + 1))

    while True:
        t = ahora()
        if t.time() >= FIN and not forzar:
            break
        if time.monotonic() - inicio > DURACION_MAX:
            relanzar()   # sigue la rueda en una corrida nueva
            break
        precios, hora = {}, None
        if t.time() >= APERTURA or forzar:
            try:
                precios, hora = panel()
                dia["error"] = None
            except Exception as e:
                dia["error"] = f"{t:%H:%M} {e}"
                print("BYMA:", e, flush=True)

        may = mayorista()
        if may is None:
            print("A3: sin precio del mayorista", flush=True)

        if precios or may:
            punto = {"t": f"{t:%H:%M}", "hora": hora, **{e: precios.get(e) for e in ESPECIES}, "may": may}
            pts = [p for p in dia["puntos"] if p["t"] != punto["t"]]
            pts.append(punto)
            dia["puntos"] = sorted(pts, key=lambda p: p["t"])
        dia["actualizado"] = t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        # Feriado: después de una hora de bonos con precios idénticos, o a las 12 sin ningún precio de bonos, no hubo rueda.
        pts = dia["puntos"]
        con_bonos = [p for p in pts if any(p.get(e) for e in ESPECIES)]
        sin_rueda = (not con_bonos and t.time() >= dt.time(12, 0) and not forzar) or \
            (len(con_bonos) >= 25 and all(all(p.get(e) == con_bonos[0].get(e) for e in ESPECIES) for p in con_bonos))
        if sin_rueda:
            print("Precios sin cambios en una hora: parece feriado, se descarta el día.")
            archivo.unlink(missing_ok=True)
            previos = sorted((DIR / "intradia").glob("20??-??-??.json"))
            hoy_json = DIR / "intradia" / "hoy.json"
            if previos:
                hoy_json.write_text(previos[-1].read_text(encoding="utf-8"), encoding="utf-8")
            else:
                hoy_json.unlink(missing_ok=True)
            publicar(f"Sin rueda {hoy}")
            break

        if pts:
            texto = json.dumps(dia, ensure_ascii=False, separators=(",", ":")) + "\n"
            archivo.write_text(texto, encoding="utf-8")
            (DIR / "intradia" / "hoy.json").write_text(texto, encoding="utf-8")
            podar()
            ok = publicar(f"Intradiario {hoy} {t:%H:%M}")
            print(f"{t:%H:%M} {precios} hora BYMA {hora} · mayorista A3 {may} · {'subido' if ok else 'NO subido'}", flush=True)

        if forzar and "--una" in sys.argv:
            break
        # duerme hasta el próximo múltiplo del intervalo
        resto = INTERVALO - (time.time() % INTERVALO)
        time.sleep(max(5, resto))


if __name__ == "__main__":
    main()
