#!/usr/bin/env python3
"""Escáner de segmentos desconectados del mapa de Waze en México.

Corre aparte del escáner del panel (otro repositorio, otro horario, otros datos) para
que nada de lo que pase aquí lo afecte. Lee el mapa igual que él: sin sesión, con el
modo práctica del editor (sandbox=true), una celda a la vez y con pausa.

Un segmento está DESCONECTADO cuando ninguno de sus dos extremos toca a otro segmento.
Waze lo dice solo: cada nodo trae la lista completa de los segmentos que llegan a él
(segIDs), aunque esos segmentos no vengan en la respuesta. Si en los dos nodos del
segmento la lista es él mismo y nadie más, está suelto.

Solo se miran las vías por las que se maneja. Los senderos, andadores, escaleras, vías
de tren y pistas van sueltos a propósito: en una sola celda de Guadalajara salieron 37
y ninguno era un error.

Uso:  python escaner/escanear.py --minutos 100
"""
import argparse
import gzip
import json
import math
import os
import re
import sys
import time
from datetime import datetime, timezone

try:
    import requests
except ImportError:
    print("Falta la librería 'requests' (pip install requests)", file=sys.stderr)
    sys.exit(1)

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GEOJSON = os.path.join(BASE, "escaner", "mx_estados.geojson")
ORDEN = os.path.join(BASE, "estado", "orden.json.gz")     # qué celdas y en qué orden (no cambia)
AVANCE = os.path.join(BASE, "estado", "avance.json")      # por dónde va y lo que ha encontrado
# Las celdas que salieron vacías se recuerdan fuera del repositorio (caché de Actions),
# para no engordarlo: si se pierde, solo se vuelven a pedir.
MEM_VACIAS = os.environ.get("MEMORIA_VACIAS", "").strip()
SALIDA = os.path.join(BASE, "datos", "desconectados.json")
MAPA = os.path.join(BASE, "datos", "mapa.json")           # por dónde ha pasado el barrido y cuándo
# Segmentos conectados pero con todos los giros en rojo (sin salida o sin entrada). Este
# archivo es a la vez lo que lee el panel y la memoria del escáner: cada renglón dice de
# qué celda salió, y al volver a pasar por esa celda sus renglones se cambian por los nuevos.
GIROS = os.path.join(BASE, "datos", "giros.json")

# La misma malla del panel: así una celda de aquí es la misma celda de allá.
BBOX_MX = [-118.45, 14.5, -86.65, 32.75]
CELDA = 0.06
MARGEN = 0.002
# El panel publica cuántos segmentos vio en cada celda. Con eso se empieza por las
# celdas que sí tienen calles y se dejan para después las vacías.
CELDAS_PANEL = "https://raw.githubusercontent.com/velezsan/panel-velezss-waze/main/docs/data/celdas.json"

ENDPOINTS = {
    "row": "https://www.waze.com/row-Descartes/app/Features",
    "usa": "https://www.waze.com/Descartes/app/Features",
}
EDITOR = {"row": "https://www.waze.com/editor?env=row", "usa": "https://www.waze.com/editor?env=usa"}
HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"),
    "Accept": "application/json, text/javascript, */*; q=0.01",
    "Accept-Language": "es-MX,es;q=0.9,en;q=0.8",
    "Referer": "https://www.waze.com/editor",
    "X-Requested-With": "XMLHttpRequest",
}
# Las vías por las que se maneja: solo esas se revisan.
TIPOS = {
    1: "Calle", 2: "Avenida principal", 3: "Autopista", 4: "Rampa", 6: "Carretera mayor",
    7: "Carretera menor", 8: "Terracería", 15: "Ferry", 17: "Camino privado",
    20: "Camino de estacionamiento", 22: "Callejón",
}
# El barrido normal pide solo las vías manejables: el nodo dice con quién conecta aunque el
# vecino sea de otro tipo y no venga en la respuesta, y eso basta para los desconectados.
TIPOS_PEDIDOS = ",".join(str(t) for t in sorted(TIPOS))
# Los giros permitidos ("connections") Waze los manda únicamente cuando se le piden TODOS
# los tipos de vía; con cualquier lista más corta esa parte llega vacía. Pero esa lectura es
# más pesada y Waze la raciona: el 21-dic-2026 aguantó unas 800 seguidas y después contestó
# 429 ("demasiadas peticiones") durante horas, y con eso se detuvo también la búsqueda de
# desconectados. Por eso los giros van aparte y a cuentagotas: unas pocas celdas por corrida
# con la lectura pesada, repartidas a lo largo de la corrida con horario fijo (nunca seguidas;
# GIROS_POR_CORRIDA es el número que de verdad se hace). Si Waze dice
# que no a una sola, los giros se detienen y descansan GIROS_ENFRIAMIENTO_H horas; el
# barrido normal sigue por su cuenta.
TIPOS_TODOS = "1,2,3,4,5,6,7,8,9,10,15,16,17,18,19,20,22"
GIROS_POR_CORRIDA = int(os.environ.get("GIROS_POR_CORRIDA", "1") or 0)
# Cada cuántos segundos va una lectura pesada; vacío = se reparten parejo en la corrida.
_cada = os.environ.get("GIROS_CADA_SEG", "").strip()
GIROS_CADA_SEG = float(_cada) if _cada else None
GIROS_ENFRIAMIENTO_H = float(os.environ.get("GIROS_ENFRIAMIENTO_H", "24") or 24)
# 30-dic-2026: Waze entregó el centro de Hermosillo con los giros incompletos y salieron 511 flechas
# rojas falsas en una sola celda (lo normal en una ciudad grande son 15 a 22; con la respuesta completa
# eran 12). Desde entonces, una celda que salga con tantas o más que este número no se cree a la primera:
# se vuelve a leer en la siguiente lectura pesada y solo se guarda lo que salga en las DOS. 0 = sin revisar.
GIROS_SOSPECHA = int(os.environ.get("GIROS_SOSPECHA", "30") or 0)
# La causa de lo de Hermosillo (encontrada el 30-dic-2026 pidiendo la misma celda de dos tamaños): Waze
# corta la lista de giros ("connections") de una respuesta cuando pasa de unos 50,000. Con 50,229 giros
# listados faltaban cientos y salían 511 flechas rojas falsas; la misma zona pedida un poco más chica
# (45,436 giros) venía completa y daba 12. Por eso, si una lectura pesada trae tantos o más giros que
# este número, no se usa: la celda se parte en cuatro y se pide cada pedazo. 0 = no revisar.
TOPE_GIROS_RESPUESTA = int(os.environ.get("TOPE_GIROS_RESPUESTA", "47000") or 0)
# Celdas (número de celda, separadas por coma) que hay que volver a leer cuanto antes, por ejemplo para
# limpiar una lectura mala. Se hacen una sola vez y cuentan dentro de las lecturas pesadas de la corrida.
GIROS_REPASAR = os.environ.get("GIROS_REPASAR", "").strip()
# Para levantar a mano un descanso que ya está corriendo: fecha y hora UTC (2026-12-26T21:00:00Z).
# Se perdona el descanso que termine antes de ese momento; uno nuevo (otro rechazo) sí se respeta.
def _a_epoca(txt):
    try:
        return datetime.fromisoformat(txt.strip().replace("Z", "+00:00")).timestamp() if txt.strip() else 0
    except ValueError:
        return 0
GIROS_PERDONAR_PAUSA_HASTA = _a_epoca(os.environ.get("GIROS_PERDONAR_PAUSA_HASTA", ""))
SIN_SALIDA, SIN_ENTRADA = 1, 2

# Freno para Waze: segundos mínimos entre una petición y la siguiente.
RITMO = float(os.environ.get("SEG_ENTRE_PETICIONES", "8") or 8)
# La franja de la frontera norte vive en dos servidores; ahí se pregunta a los dos.
FRANJA_GRADOS = 0.6
PAIS_MX = 145            # el número de México en Waze
MARCA_CADA_SEG = float(os.environ.get("MARCA_CADA_SEG", "300"))   # cada cuánto se apunta por dónde va
# Las flechas rojas (lectura pesada) llevan su propio cursor: también se apunta por dónde van, para su mapa.
G_MARCA_CADA_SEG = float(os.environ.get("G_MARCA_CADA_SEG", "1800"))
VACIAS_CADA = 5          # una celda sin segmentos se vuelve a mirar cada tantas vueltas
MAX_FALLOS_SEGUIDOS = 8

FRONTERA_USA = [
    (-117.13, 32.54), (-114.72, 32.72), (-111.07, 31.33), (-108.21, 31.33),
    (-108.21, 31.78), (-106.53, 31.79), (-104.92, 30.61), (-104.40, 29.57),
    (-103.11, 29.03), (-102.40, 29.85), (-101.40, 29.77), (-100.96, 29.35),
    (-99.51, 27.60), (-99.11, 26.42), (-98.20, 26.06), (-97.14, 25.87),
]
ALIAS_ESTADOS = {
    "veracruz de ignacio de la llave": "Veracruz", "coahuila de zaragoza": "Coahuila",
    "michoacan de ocampo": "Michoacán", "michoacán de ocampo": "Michoacán",
    "queretaro de arteaga": "Querétaro", "querétaro de arteaga": "Querétaro",
    "estado de mexico": "México", "estado de méxico": "México",
    "distrito federal": "Ciudad de México", "mexico city": "Ciudad de México",
}


def log(msg):
    print(f"[{datetime.now(timezone.utc).strftime('%H:%M:%S')}] {msg}", flush=True)


def ahora_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M")


def minuto(iso=None):
    """Minutos desde 1970 (UTC): de ahora, o de una fecha 'AAAA-MM-DDTHH:MM'."""
    if iso:
        try:
            d = datetime.strptime(iso[:16], "%Y-%m-%dT%H:%M").replace(tzinfo=timezone.utc)
            return int(d.timestamp() // 60)
        except ValueError:
            pass
    return int(time.time() // 60)


def marcar(e, cursor=None):
    """Apunta 'a esta hora el barrido iba en tal celda'. Con esas marcas (y el orden de
    las celdas, que no cambia) el panel pinta el mapa de hace cuánto se revisó cada zona."""
    marcas = e.setdefault("marcas", [])
    nueva = [e["vuelta"], e["cursor"] if cursor is None else cursor, minuto()]
    if len(marcas) >= 2 and marcas[-1][:2] == nueva[:2] and marcas[-2][:2] == nueva[:2]:
        marcas[-1] = nueva          # sin avance (p. ej. corridas bloqueadas): no se amontonan
    else:
        marcas.append(nueva)


def marcar_g(e):
    """Lo mismo que marcar(), pero para el cursor de las flechas rojas: [celda del orden, minuto].
    Ese cursor da la vuelta solo (al llegar al final sigue en 0), así que no lleva número de vuelta;
    se guardan las marcas de la última vuelta completa y lo más viejo se va borrando."""
    g = e.get("g_cursor")
    if not isinstance(g, int):
        return
    marcas = e.setdefault("g_marcas", [])
    nueva = [g, minuto()]
    if len(marcas) >= 2 and marcas[-1][0] == g and marcas[-2][0] == g:
        marcas[-1] = nueva          # sin avance (descanso, rechazo): no se amontonan
    else:
        marcas.append(nueva)
    recortar_g(marcas, len(e["orden"]))


def recortar_g(marcas, n):
    """Quita del principio las marcas que ya quedaron tapadas por una vuelta más nueva."""
    avance = sum((b[0] - a[0]) % n for a, b in zip(marcas, marcas[1:]))
    while len(marcas) > 2 and avance - (marcas[1][0] - marcas[0][0]) % n >= n:
        avance -= (marcas[1][0] - marcas[0][0]) % n
        del marcas[0]


def sembrar_g_marcas(e, giros):
    """Una sola vez: arma las marcas de lo que las flechas rojas ya recorrieron antes de que
    existieran, con lo que sí quedó guardado: cada segmento con flecha roja trae la celda y la
    hora en que se leyó. Entre dos lecturas separadas por más de 3 h (un descanso) las celdas
    de en medio se apuntan con la hora vieja, para no presumir de más recientes."""
    orden = e["orden"]
    g = e.get("g_cursor")
    if not isinstance(g, int):
        return []
    lugar = {c: i for i, c in enumerate(orden)}
    puntos = sorted((minuto(regs[0][12]), lugar[c]) for c, regs in giros.items() if regs and c in lugar)
    marcas, ult = [], None
    for t, p in puntos:
        if ult is None:
            marcas.append([p, t])
        elif t - ult[0] > 180 and p != ult[1]:
            marcas.append([p, ult[0] + 1])
        marcas.append([(p + 1) % len(orden), t])
        ult = (t, (p + 1) % len(orden))
    fin = minuto((e.get("giros_sonda") or {}).get("cuando")) if e.get("giros_sonda") else minuto()
    if not marcas or marcas[-1][0] != g:
        marcas.append([g, max(fin, marcas[-1][1] if marcas else fin)])
    # adelgazar: basta una marca cada 20 minutos (se respetan los saltos de un descanso)
    delgadas = []
    for i, m in enumerate(marcas):
        if (i in (0, len(marcas) - 1) or m[1] - delgadas[-1][1] >= 20
                or marcas[i + 1][1] - m[1] > 180 or m[1] - marcas[i - 1][1] > 180):
            delgadas.append(m)
    recortar_g(delgadas, len(orden))
    return delgadas


def distancia_a_frontera(lon, lat):
    """Distancia aproximada (en grados) del punto a la frontera con EUA."""
    mejor = 1e9
    for (x1, y1), (x2, y2) in zip(FRONTERA_USA, FRONTERA_USA[1:]):
        dx, dy = x2 - x1, y2 - y1
        den = dx * dx + dy * dy
        t = 0.0 if den == 0 else max(0.0, min(1.0, ((lon - x1) * dx + (lat - y1) * dy) / den))
        d = math.hypot(lon - (x1 + t * dx), lat - (y1 + t * dy))
        mejor = min(mejor, d)
    return mejor


class EstadosMX:
    """En qué estado de México cae una coordenada (o en ninguno)."""

    def __init__(self, ruta):
        with open(ruta, encoding="utf-8") as f:
            gj = json.load(f)
        self.estados = []
        for ft in gj.get("features", []):
            nombre = ft.get("properties", {}).get("name", "")
            geom = ft.get("geometry", {})
            polis = [geom["coordinates"]] if geom.get("type") == "Polygon" else geom.get("coordinates", [])
            anillos = []
            for poli in polis:
                if poli:
                    a = poli[0]
                    xs, ys = [p[0] for p in a], [p[1] for p in a]
                    anillos.append((min(xs), min(ys), max(xs), max(ys), a))
            self.estados.append((nombre, anillos))

    @staticmethod
    def _dentro(lon, lat, anillo):
        dentro, j = False, len(anillo) - 1
        for i in range(len(anillo)):
            xi, yi = anillo[i][0], anillo[i][1]
            xj, yj = anillo[j][0], anillo[j][1]
            if (yi > lat) != (yj > lat) and lon < (xj - xi) * (lat - yi) / (yj - yi) + xi:
                dentro = not dentro
            j = i
        return dentro

    def estado_de(self, lon, lat):
        """Nombre del estado, o '' si el punto no cae dentro de ninguno."""
        for nombre, anillos in self.estados:
            for (x1, y1, x2, y2, a) in anillos:
                if x1 <= lon <= x2 and y1 <= lat <= y2 and self._dentro(lon, lat, a):
                    return nombre
        return ""

    def nombres(self):
        return {n for n, _a in self.estados}


# ------------------------------------------------------------------ la malla
LON1, LAT1, LON2, LAT2 = BBOX_MX
COLS = max(1, math.ceil((LON2 - LON1) / CELDA))
FILAS = max(1, math.ceil((LAT2 - LAT1) / CELDA))


def bbox_de(idx):
    f, c = divmod(idx, COLS)
    x1, y1 = LON1 + c * CELDA, LAT1 + f * CELDA
    return [x1 - MARGEN, y1 - MARGEN, min(x1 + CELDA, LON2) + MARGEN, min(y1 + CELDA, LAT2) + MARGEN]


def celdas_de_mexico(estados):
    """Las celdas de la malla que tocan algún estado (nueve puntos de prueba por celda)."""
    out = []
    for idx in range(COLS * FILAS):
        f, c = divmod(idx, COLS)
        x1, y1 = LON1 + c * CELDA, LAT1 + f * CELDA
        x2, y2 = x1 + CELDA, y1 + CELDA
        mx, my = (x1 + x2) / 2, (y1 + y2) / 2
        if any(estados.estado_de(px, py) for px, py in
               ((mx, my), (x1, y1), (x2, y1), (x1, y2), (x2, y2), (mx, y1), (mx, y2), (x1, my), (x2, my))):
            out.append(idx)
    return out


# ------------------------------------------------------------------ Waze
class Bloqueo(Exception):
    """Waze contestó 401, 403 o 429: hay que parar y no insistir."""


class AreaGrande(Exception):
    pass


_ultima = [0.0]


def nueva_sesion(env):
    s = requests.Session()
    s.headers.update(HEADERS)
    try:  # la página del editor en modo práctica deja las cookies que hacen falta
        s.get(EDITOR[env], timeout=30)
    except requests.RequestException:
        pass
    return s


def pedir(sesion, env, bbox, tipos=None):
    falta = RITMO - (time.time() - _ultima[0])
    if falta > 0:
        time.sleep(falta)
    _ultima[0] = time.time()
    r = sesion.get(ENDPOINTS[env], timeout=90, params={
        "bbox": ",".join(f"{v:.6f}" for v in bbox), "language": "es", "v": "2", "apiV2": "true",
        "roadTypes": tipos or TIPOS_PEDIDOS, "zoomLevel": "17", "sandbox": "true"})
    texto = r.text[:400]
    if r.status_code in (401, 403, 429):
        raise Bloqueo(f"HTTP {r.status_code}: {texto[:120]}")
    bajo = texto.lower()
    if r.status_code == 400 or "exceed" in bajo or "maximum" in bajo:
        raise AreaGrande(texto[:200])
    r.raise_for_status()
    data = r.json()
    if isinstance(data, dict) and "error" in data:
        err = str(data["error"])
        if any(p in err.lower() for p in ("area", "exceed", "large")):
            raise AreaGrande(err[:200])
        raise RuntimeError(err[:200])
    return data


def giros_listados(data):
    """Cuántos giros trae una respuesta en "connections" (permitidos o no)."""
    con = data.get("connections") if isinstance(data, dict) else None
    if not isinstance(con, dict):
        return 0
    return sum(len(v) for v in con.values() if isinstance(v, dict))


def pedir_partiendo(sesion, env, bbox, cuenta, prof=0, tipos=None):
    """Pide un bbox; si Waze dice que es muy grande, lo parte en cuatro. Devuelve respuestas.

    En la lectura pesada también se parte cuando la respuesta trae tantos giros que Waze
    pudo haber cortado la lista (ver TOPE_GIROS_RESPUESTA): una lista cortada pinta flechas
    rojas donde no las hay."""
    try:
        d = pedir(sesion, env, bbox, tipos)
    except AreaGrande:
        d = None
    cuenta["pet"] += 1
    if d is not None:
        n_giros = giros_listados(d) if tipos == TIPOS_TODOS and TOPE_GIROS_RESPUESTA > 0 else 0
        if TOPE_GIROS_RESPUESTA <= 0 or n_giros < TOPE_GIROS_RESPUESTA:
            return [d]
        log(f"Giros: la respuesta trae {n_giros} giros listados y Waze corta cerca de 50,000; "
            f"se parte en cuatro (nivel {prof + 1}).")
    if prof >= 4:
        return []
    x1, y1, x2, y2 = bbox
    mx, my = (x1 + x2) / 2, (y1 + y2) / 2
    out = []
    for sub in ([x1, y1, mx, my], [mx, y1, x2, my], [x1, my, mx, y2], [mx, my, x2, y2]):
        out.extend(pedir_partiendo(sesion, env, sub, cuenta, prof + 1, tipos))
    return out


def objetos(data, clave):
    v = data.get(clave)
    if isinstance(v, dict):
        v = v.get("objects", [])
    return v if isinstance(v, list) else []


def punto_medio(coords):
    """El punto que deja la mitad del largo del segmento de cada lado."""
    pts = [(float(p[0]), float(p[1])) for p in coords]
    if len(pts) == 1:
        return pts[0]
    cos_lat = math.cos(math.radians(pts[0][1])) or 1.0
    tramos = [math.hypot((b[0] - a[0]) * cos_lat, b[1] - a[1]) for a, b in zip(pts, pts[1:])]
    total = sum(tramos)
    if total <= 0:
        return pts[0]
    meta, andado = total / 2.0, 0.0
    for (a, b), largo in zip(zip(pts, pts[1:]), tramos):
        if andado + largo >= meta:
            f = (meta - andado) / largo if largo else 0.0
            return a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f
        andado += largo
    return pts[-1]


def fecha_corta(ms):
    if isinstance(ms, (int, float)) and ms > 0:
        try:
            return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y-%m-%d")
        except (ValueError, OSError, OverflowError):
            return ""
    return ms[:10] if isinstance(ms, str) and len(ms) >= 10 else ""


class Catalogos:
    """Calles, ciudades, estados y usuarios de una respuesta, para describir un segmento."""
    def __init__(self, data):
        self.calles = {s.get("id"): s for s in objetos(data, "streets")}
        self.ciudades = {c.get("id"): c for c in objetos(data, "cities")}
        self.estados = {e.get("id"): e for e in objetos(data, "states")}
        self.usuarios = {u.get("id"): (u.get("userName") or "") for u in objetos(data, "users")}

    def registro(self, seg, env):
        """Lo que se guarda de un segmento, o None si no trae geometría."""
        coords = (seg.get("geometry") or {}).get("coordinates") or []
        if not coords:
            return None
        try:
            lon, lat = punto_medio(coords)
        except (TypeError, ValueError, IndexError):
            return None
        calle = self.calles.get(seg.get("primaryStreetID")) or {}
        ciudad = self.ciudades.get(calle.get("cityID")) or {}
        est = self.estados.get(ciudad.get("stateID")) or {}
        if seg.get("updatedOn"):
            quien, cuando = seg.get("updatedBy"), seg.get("updatedOn")
        else:
            quien, cuando = seg.get("createdBy"), seg.get("createdOn")
        lr = seg.get("lockRank")
        return {
            "id": seg.get("id"), "env": env, "lon": round(lon, 6), "lat": round(lat, 6),
            "rt": seg.get("roadType"), "m": int(seg.get("length") or 0),
            "nom": "" if calle.get("isEmpty") else (calle.get("name") or "").strip()[:80],
            "ciu": "" if ciudad.get("isEmpty") else (ciudad.get("name") or "").strip()[:60],
            "edo": (est.get("name") or "").strip(), "pais": est.get("countryID"),
            "ed": (self.usuarios.get(quien) or "")[:40], "ef": fecha_corta(cuando),
            "lk": (lr + 1) if isinstance(lr, int) else 1,
        }


def desconectados(data, env):
    """Los segmentos de una respuesta que no tocan a ningún otro. Devuelve (lista, cuántos segmentos había)."""
    segs = objetos(data, "segments")
    nodos = {n.get("id"): n for n in objetos(data, "nodes")}
    cat = Catalogos(data)
    out = []
    for seg in segs:
        sid = seg.get("id")
        if sid is None or seg.get("roadType") not in TIPOS:
            continue
        suelto = True
        for k in ("fromNodeID", "toNodeID"):
            nodo = nodos.get(seg.get(k))
            # sin el nodo no se puede saber: lo decidirá la celda donde sí venga
            if not nodo or not isinstance(nodo.get("segIDs"), list) or any(x != sid for x in nodo["segIDs"]):
                suelto = False
                break
        if not suelto:
            continue
        r = cat.registro(seg, env)
        if r:
            out.append(r)
    return out, len(segs)


def _permitido(v):
    """Un giro de "connections": true = permitido; un objeto = permitido con condiciones."""
    if isinstance(v, dict):
        return v.get("navigable", True) is not False
    return v is True


def giros_en_rojo(data, env):
    """Segmentos conectados a otros pero con todos los giros en rojo en algún extremo.

    Waze manda en "connections" los giros permitidos: {"<segmento><f|r>": {"<segmento><f|r>": true}}.
    "f" es recorrer el segmento de su nodo A a su nodo B, y "r" al revés. Un giro que no viene
    (o viene en false) es una flecha roja. Para cada sentido en que se puede manejar el segmento:

      · sin salida: en el nodo donde termina hay otra vía por la que se podría seguir, pero
        ningún giro permitido hacia ninguna;
      · sin entrada: en el nodo donde empieza hay otra vía desde la que se podría llegar, pero
        ningún giro permitido desde ninguna.

    Una calle cerrada (nodo sin más vías) no cuenta: ahí no hay giro que falte. Solo se juzga un
    extremo cuando su nodo viene completo en la respuesta; si no, lo decide la celda vecina.
    Devuelve registros como los de desconectados(), con "que" = SIN_SALIDA | SIN_ENTRADA.
    """
    con = data.get("connections")
    if not isinstance(con, dict) or not con:
        return []
    segs = {s.get("id"): s for s in objetos(data, "segments") if s.get("id") is not None}
    nodos = {n.get("id"): n for n in objetos(data, "nodes")}

    def manejable(sid):
        s = segs.get(sid)
        return s is None or s.get("roadType") in TIPOS    # si no vino, no se le niega

    sale, entra = {}, {}          # "123f" -> a cuáles puede girar / desde cuáles le llegan
    de_paso = set()               # segmentos por los que pasa un giro largo (cajas de cruce, rutas)
    for origen, destinos in con.items():
        if not isinstance(destinos, dict):
            continue
        for destino, v in destinos.items():
            if not _permitido(v):
                continue
            if isinstance(v, dict) and isinstance(v.get("segmentPath"), list):
                de_paso.update(v["segmentPath"])
            try:
                id_o, id_d = int(origen[:-1]), int(destino[:-1])
            except (TypeError, ValueError):
                continue
            if id_o == id_d or not manejable(id_o) or not manejable(id_d):
                continue          # la vuelta en U sobre sí mismo no es salida ni entrada
            sale.setdefault(origen, set()).add(destino)
            entra.setdefault(destino, set()).add(origen)

    def se_aleja(t, nodo):        # ¿se puede manejar por t alejándose de ese nodo?
        return bool((t.get("fromNodeID") == nodo and t.get("fwdDirection"))
                    or (t.get("toNodeID") == nodo and t.get("revDirection")))

    def se_acerca(t, nodo):
        return bool((t.get("toNodeID") == nodo and t.get("fwdDirection"))
                    or (t.get("fromNodeID") == nodo and t.get("revDirection")))

    cat = None
    out = []
    for sid, seg in segs.items():
        if seg.get("roadType") not in TIPOS or sid in de_paso:
            continue              # por los de paso sí se circula, aunque sus giros sueltos estén en rojo
        que = 0
        for d, activo in (("f", seg.get("fwdDirection")), ("r", seg.get("revDirection"))):
            if not activo:
                continue
            n_fin = seg.get("toNodeID") if d == "f" else seg.get("fromNodeID")
            n_ini = seg.get("fromNodeID") if d == "f" else seg.get("toNodeID")
            for bit, nid in ((SIN_SALIDA, n_fin), (SIN_ENTRADA, n_ini)):
                nodo = nodos.get(nid)
                if not nodo or nodo.get("partial") or not isinstance(nodo.get("segIDs"), list):
                    continue
                if any(o not in segs for o in nodo["segIDs"]):
                    continue      # falta algún vecino en la respuesta: no se juzga a medias
                otros = [segs[o] for o in nodo["segIDs"] if o != sid and segs[o].get("roadType") in TIPOS]
                if bit == SIN_SALIDA:
                    if any(se_aleja(o, nid) for o in otros) and not sale.get(f"{sid}{d}"):
                        que |= bit
                elif any(se_acerca(o, nid) for o in otros) and not entra.get(f"{sid}{d}"):
                    que |= bit
        if not que:
            continue
        cat = cat or Catalogos(data)
        r = cat.registro(seg, env)
        if r:
            r["que"] = que
            out.append(r)
    return out


# ------------------------------------------------------------------ memoria
def leer_json(ruta, vacio):
    try:
        abre = gzip.open if ruta.endswith(".gz") else open
        with abre(ruta, "rt", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return vacio


def escribir_json(ruta, dato):
    os.makedirs(os.path.dirname(ruta), exist_ok=True)
    tmp = ruta + ".tmp"
    abre = gzip.open if ruta.endswith(".gz") else open
    with abre(tmp, "wt", encoding="utf-8") as f:
        json.dump(dato, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, ruta)


def orden_de_celdas(mx):
    """Primero las celdas donde el panel ya vio segmentos; luego las demás de México."""
    try:
        r = requests.get(CELDAS_PANEL, timeout=60)
        r.raise_for_status()
        d = r.json()
        if (d.get("cols"), d.get("filas"), d.get("celda")) != (COLS, FILAS, CELDA):
            raise ValueError("la malla del panel ya no es la misma")
        con = {int(k) for k, v in (d.get("celdas") or {}).items() if v and v[0]}
    except Exception as e:  # sin esa lista se barre México tal cual, de sur a norte
        log(f"No pude leer las celdas del panel ({e}); barrido parejo")
        return list(mx)
    primero = [i for i in mx if i in con]
    resto = [i for i in mx if i not in con]
    log(f"Celdas de México: {len(mx)}; con segmentos según el panel: {len(primero)}")
    return primero + resto


CAMPOS = ["id", "env", "lon", "lat", "rt", "m", "estado", "ciudad", "nombre", "ed", "ef", "lk", "visto"]


def estado_mexicano(r, estados_mx):
    """El estado de México de un registro, o "" si el segmento no es de México."""
    edo = ALIAS_ESTADOS.get((r.get("edo") or "").lower(), r.get("edo") or "")
    if edo in estados_mx.nombres():
        return edo
    if edo or r.get("pais") not in (None, PAIS_MX):
        return ""                # Waze dice que es de otro país (Guatemala, Belice, EUA)
    # sin calle no hay estado de Waze: se saca del mapa de estados
    edo = estados_mx.estado_de(r["lon"], r["lat"])
    if not edo and r["env"] == "row":
        # el contorno de los estados es burdo en la costa: se prueba a un lado
        for dx, dy in ((0, .02), (0, -.02), (.02, 0), (-.02, 0)):
            edo = estados_mx.estado_de(r["lon"] + dx, r["lat"] + dy)
            if edo:
                break
    return edo or ""             # "" = del otro lado de la frontera o en el mar


CAMPOS_GIROS = CAMPOS + ["que", "celda"]


def leer_giros(malla):
    """Lo ya encontrado de giros en rojo, agrupado por celda: {celda: [renglones]}."""
    d = leer_json(GIROS, {})
    por_celda = {}
    if d.get("malla") == malla and d.get("campos") == CAMPOS_GIROS:
        for r in d.get("lista") or []:
            if isinstance(r, list) and len(r) == len(CAMPOS_GIROS):
                por_celda.setdefault(r[-1], []).append(r)
    return por_celda


def publicar_giros(e, giros, malla):
    """Escribe datos/giros.json, un renglón por línea para que cada versión pese poco."""
    lista = sorted((r for regs in giros.values() for r in regs), key=lambda r: (r[-1], r[0]))
    cab = json.dumps({
        "actualizado": ahora_iso(), "malla": malla, "vuelta": e["vuelta"],
        "celdas_total": len(e["orden"]),
        # celdas ya revisadas con la lógica de giros (empezó después que la de desconectados)
        "celdas_revisadas": min(e.get("giros_celdas", 0), len(e["orden"])),
        # cómo le fue a la última lectura pesada: {"cuando", "http" (200 bien, 429 Waze dijo que no), "celdas"}
        "sonda": e.get("giros_sonda"),
        "tipos": {str(k): v for k, v in TIPOS.items()},
        "campos": CAMPOS_GIROS, "que": {"1": "Sin salida", "2": "Sin entrada", "3": "Sin salida ni entrada"},
        "total": len({(r[1], r[0]) for r in lista}), "lista": "@@",
    }, ensure_ascii=False, separators=(",", ":"))
    antes, despues = cab.split('"@@"')
    os.makedirs(os.path.dirname(GIROS), exist_ok=True)
    tmp = GIROS + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(antes + "[\n" + ",\n".join(
            json.dumps(r, ensure_ascii=False, separators=(",", ":")) for r in lista) + "\n]" + despues)
    os.replace(tmp, GIROS)
    log(f"Publicado: {len(lista)} segmentos con giros en rojo; "
        f"{min(e.get('giros_celdas', 0), len(e['orden']))} celdas revisadas")


def revisar_giros(e, giros, vacias, sesiones, cuenta, estados_mx, tope):
    """Revisa unas pocas celdas con la lectura pesada (la que trae los giros).

    Lleva su propio cursor sobre el mismo orden de celdas. Devuelve cómo le fue:
    {"cuando", "http", "celdas"}; "http" es 200 si todo bien y el código de Waze si se negó.
    """
    orden = e["orden"]
    g = e.get("g_cursor")
    if not isinstance(g, int) or not 0 <= g < len(orden):
        g = e["cursor"] % len(orden)       # sigue donde se quedó cuando iban juntos
    resultado = {"cuando": ahora_iso(), "http": 200, "celdas": 0}
    saltadas = 0
    while resultado["celdas"] < tope and saltadas < len(orden):
        # Qué celda toca: primero la que quedó en duda (hay que confirmarla), luego las que se
        # pidió repasar y, si no hay ninguna, la siguiente del recorrido normal.
        duda = e.get("giros_duda") if isinstance(e.get("giros_duda"), dict) else None
        cola = e.get("giros_repasar") if isinstance(e.get("giros_repasar"), list) else []
        if duda and isinstance(duda.get("celda"), int):
            idx, modo = duda["celda"], "confirmar"
        elif cola:
            idx, modo = cola[0], "repasar"
        else:
            idx, modo = orden[g], "normal"
            vista_vacia = vacias["celdas"].get(str(idx))
            if vista_vacia is not None and e["vuelta"] - vista_vacia < VACIAS_CADA:
                g = (g + 1) % len(orden)        # sin segmentos no hay giros que mirar
                saltadas += 1
                e["giros_celdas"] = e.get("giros_celdas", 0) + 1
                continue
        bb = bbox_de(idx)
        f, c = divmod(idx, COLS)
        cx, cy = LON1 + (c + .5) * CELDA, LAT1 + (f + .5) * CELDA
        envs = ["row", "usa"] if distancia_a_frontera(cx, cy) < FRANJA_GRADOS else ["row"]
        pet_antes = cuenta["pet"]
        try:
            por_env = {}
            for env in envs:
                if env not in sesiones:
                    sesiones[env] = nueva_sesion(env)
                rojos, n = {}, 0
                for data in pedir_partiendo(sesiones[env], env, bb, cuenta, tipos=TIPOS_TODOS):
                    n += len(objetos(data, "segments"))
                    for r in giros_en_rojo(data, env):
                        if r["id"] in rojos:      # celda partida en cuatro: se juntan los extremos
                            r["que"] |= rojos[r["id"]]["que"]
                        rojos[r["id"]] = r
                por_env[env] = (n, list(rojos.values()))
        except Bloqueo as ex:
            codigo = re.match(r"HTTP (\d+)", str(ex))
            resultado["http"] = int(codigo.group(1)) if codigo else 429
            log(f"Giros: Waze no dejó la lectura pesada ({str(ex)[:60]}). Se deja para la siguiente corrida.")
            break
        except Exception as ex:               # red, JSON roto…: se reintenta en la siguiente corrida
            resultado["http"] = 0
            log(f"Giros: la celda {idx} falló: {str(ex)[:120]}")
            # Una celda que falla siempre no debe atorar a las demás: a la tercera seguida se suelta.
            fallos = e.get("giros_fallos") if isinstance(e.get("giros_fallos"), dict) else {}
            veces = fallos.get("n", 0) + 1 if fallos.get("celda") == idx else 1
            if veces < 3:
                e["giros_fallos"] = {"celda": idx, "n": veces}
                break
            e.pop("giros_fallos", None)
            if modo == "confirmar":
                modo = duda.get("origen") if duda.get("origen") in ("normal", "repasar") else "normal"
                e.pop("giros_duda", None)
            if modo == "repasar":
                # se pidió limpiar esta celda y no se pudo releer: lo que había no es de fiar
                giros.pop(idx, None)
                e["giros_repasar"] = [c for c in cola if c != idx]
            else:
                g = (g + 1) % len(orden)
                e["giros_celdas"] = e.get("giros_celdas", 0) + 1
            log(f"Giros: la celda {idx} falló {veces} veces seguidas; se suelta y sigue con las demás.")
            break
        e.pop("giros_fallos", None)
        # una celda que hubo que partir gastó más lecturas pesadas: se descuentan de la dosis
        resultado["celdas"] += max(0, cuenta["pet"] - pet_antes - len(envs))
        dueno = max(envs, key=lambda v: (por_env[v][0], v == "row"))
        sello = ahora_iso()
        de_la_celda = []
        for r in por_env[dueno][1]:
            edo = estado_mexicano(r, estados_mx)
            if edo:
                de_la_celda.append([r["id"], r["env"], r["lon"], r["lat"], r["rt"], r["m"], edo, r["ciu"],
                                    r["nom"], r["ed"], r["ef"], r["lk"], sello, r["que"], idx])
        if modo == "confirmar":
            # segunda lectura de una celda sospechosa: vale solo lo que salió en las dos
            antes = duda.get("ids") if isinstance(duda.get("ids"), dict) else {}
            n_segunda, ambas = len(de_la_celda), []
            for r in de_la_celda:
                try:
                    que = r[13] & int(antes.get(f"{r[1]}:{r[0]}", 0))
                except (TypeError, ValueError):
                    que = 0
                if que:
                    r[13] = que
                    ambas.append(r)
            log(f"Giros: celda {idx} releída. Primera lectura {len(antes)}, segunda {n_segunda}, "
                f"en las dos {len(ambas)}: se guardan solo esos.")
            de_la_celda = ambas
            modo = duda.get("origen") if duda.get("origen") in ("normal", "repasar") else "normal"
            e.pop("giros_duda", None)
        elif GIROS_SOSPECHA > 0 and len(de_la_celda) >= GIROS_SOSPECHA:
            # demasiadas para una sola celda: puede ser una respuesta incompleta de Waze.
            # No se guarda ni se avanza; la siguiente lectura pesada vuelve a pedir esta celda.
            e["giros_duda"] = {"celda": idx, "origen": modo, "cuando": sello,
                               "ids": {f"{r[1]}:{r[0]}": r[13] for r in de_la_celda}}
            log(f"Giros: la celda {idx} salió con {len(de_la_celda)} giros en rojo; "
                f"se vuelve a leer antes de creerle.")
            resultado["celdas"] += 1
            continue
        if de_la_celda:
            giros[idx] = de_la_celda
        else:
            giros.pop(idx, None)
        if modo == "repasar":
            e["giros_repasar"] = [c for c in cola if c != idx]
        else:
            g = (g + 1) % len(orden)
            e["giros_celdas"] = e.get("giros_celdas", 0) + 1
        resultado["celdas"] += 1
    e["g_cursor"] = g
    return resultado


def publicar(e, estados_mx):
    """Arma datos/desconectados.json con todo lo encontrado hasta ahora."""
    vistos = {}
    for regs in e["hallazgos"].values():
        for r in regs:
            edo = estado_mexicano(r, estados_mx)
            if not edo:
                continue             # del otro lado de la frontera o en el mar
            clave = f'{r["env"]}{r["id"]}'
            previo = vistos.get(clave)
            if previo is None or r.get("visto", "") > previo[12]:
                vistos[clave] = [r["id"], r["env"], r["lon"], r["lat"], r["rt"], r["m"], edo, r["ciu"],
                                 r["nom"], r["ed"], r["ef"], r["lk"], r.get("visto", "")]
    lista = sorted(vistos.values(), key=lambda x: (x[6], x[7], x[0]))
    hechas = min(e["cursor"], len(e["orden"]))
    os.makedirs(os.path.dirname(SALIDA), exist_ok=True)
    with open(SALIDA, "w", encoding="utf-8") as f:
        json.dump({
            "actualizado": ahora_iso(), "vuelta": e["vuelta"],
            "celdas_total": len(e["orden"]), "celdas_hechas": hechas,
            "vuelta_empezo": e.get("empezo", ""),
            "tipos": {str(k): v for k, v in TIPOS.items()},
            "campos": CAMPOS, "total": len(lista), "lista": lista,
        }, f, ensure_ascii=False, separators=(",", ":"))
    log(f"Publicado: {len(lista)} segmentos desconectados; vuelta {e['vuelta']}, "
        f"{hechas} de {len(e['orden'])} celdas")
    with open(MAPA, "w", encoding="utf-8") as f:
        json.dump({
            "actualizado": ahora_iso(), "bbox": BBOX_MX, "celda": CELDA, "cols": COLS, "filas": FILAS,
            "vuelta": e["vuelta"], "cursor": hechas, "total": len(e["orden"]),
            "marcas": e.get("marcas", []),
            # las flechas rojas van aparte: por dónde va su cursor y sus marcas [celda del orden, minuto]
            "g_cursor": e.get("g_cursor"), "g_marcas": e.get("g_marcas", []),
        }, f, separators=(",", ":"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--minutos", type=float, default=100)
    ap.add_argument("--celdas", type=int, default=0, help="tope de celdas (para pruebas)")
    args = ap.parse_args()
    limite = time.time() + args.minutos * 60
    estados_mx = EstadosMX(GEOJSON)

    malla = [COLS, FILAS, CELDA]
    o = leer_json(ORDEN, {})
    if o.get("malla") != malla or not o.get("orden"):
        log("Primera corrida: calculando qué celdas son de México…")
        o = {"malla": malla, "orden": orden_de_celdas(celdas_de_mexico(estados_mx))}
        escribir_json(ORDEN, o)
    e = leer_json(AVANCE, {})
    if e.get("malla") != malla:
        e = {"malla": malla, "cursor": 0, "vuelta": 1, "hallazgos": {}, "empezo": ahora_iso()}
    e["orden"] = o["orden"]
    orden, hallazgos = e["orden"], e["hallazgos"]
    giros = leer_giros(malla)
    if not any(m[0] == e["vuelta"] for m in e.setdefault("marcas", [])):
        e["marcas"].append([e["vuelta"], 0, minuto(e.get("empezo"))])
    marcar(e)
    ultima_marca = time.time()
    if not isinstance(e.get("g_cursor"), int):
        e["g_cursor"] = e["cursor"] % len(orden)   # arranque en limpio: empieza donde va el barrido
    if "g_marcas" not in e:
        e["g_marcas"] = sembrar_g_marcas(e, giros)
        log(f"Flechas rojas: se arman {len(e['g_marcas'])} marcas para el mapa con lo ya recorrido.")
    marcar_g(e)
    ultima_marca_g = time.time()
    if GIROS_REPASAR and e.get("giros_repasar_pedido") != GIROS_REPASAR:
        validas = set(orden)
        pedidas = [int(x) for x in re.split(r"[,\s]+", GIROS_REPASAR) if x.isdigit()]
        e["giros_repasar"] = [c for c in dict.fromkeys(pedidas) if c in validas]
        e["giros_repasar_pedido"] = GIROS_REPASAR      # para no repetirlo en cada corrida
        log(f"Giros: se van a repasar {len(e['giros_repasar'])} celdas pedidas a mano: {e['giros_repasar']}")
    # celda vacía -> en qué vuelta se vio vacía
    vacias = leer_json(MEM_VACIAS, {}) if MEM_VACIAS else {}
    if vacias.get("malla") != malla:
        vacias = {"malla": malla, "celdas": {}}
    log(f"Vuelta {e['vuelta']}, celda {e['cursor']} de {len(orden)}; "
        f"celdas vacías recordadas: {len(vacias['celdas'])}")

    sesiones = {}
    cuenta = {"pet": 0}
    hechas = fallos = 0
    motivo = "se acabó el tiempo"
    # Los giros (lectura pesada): pocos por corrida y repartidos, uno cada tantos minutos.
    giros_tope = GIROS_POR_CORRIDA
    pausa = e.get("giros_pausa_hasta") or 0
    if pausa and time.time() < pausa <= GIROS_PERDONAR_PAUSA_HASTA:
        log("Giros: se levanta el descanso antes de tiempo, por indicación (GIROS_PERDONAR_PAUSA_HASTA).")
        e.pop("giros_pausa_hasta", None)
        pausa = 0
    if giros_tope > 0 and time.time() < pausa:
        log(f"Giros: en descanso {round((pausa - time.time()) / 3600, 1)} h más; Waze se negó la última vez.")
        giros_tope = 0
    giros_cada = GIROS_CADA_SEG if GIROS_CADA_SEG is not None else args.minutos * 60 / (giros_tope + 1)
    siguiente_giro = time.time() + giros_cada
    giros_hechos = 0
    pet_al_giro = -1        # cuántas peticiones iban al hacer la última lectura pesada
    sonda = None
    while time.time() < limite:
        if args.celdas and hechas >= args.celdas:
            motivo = "tope de celdas"
            break
        # Horario fijo: cada lectura pesada toca a su hora aunque la anterior se haya atrasado.
        # Así el número de la corrida se cumple (antes el atraso se iba sumando y con 120 solo
        # cabían unas 90). Entre dos pesadas va siempre al menos una petición ligera, y si la
        # corrida se atora no se reponen de golpe más de una.
        if giros_hechos < giros_tope and time.time() >= siguiente_giro and cuenta["pet"] != pet_al_giro:
            r = revisar_giros(e, giros, vacias, sesiones, cuenta, estados_mx, 1)
            siguiente_giro = max(siguiente_giro + giros_cada, time.time() - giros_cada)
            pet_al_giro = cuenta["pet"]
            giros_hechos += r["celdas"]
            sonda = {"cuando": r["cuando"], "http": r["http"], "celdas": giros_hechos}
            if time.time() - ultima_marca_g >= G_MARCA_CADA_SEG or r["http"] != 200:
                marcar_g(e)
                ultima_marca_g = time.time()
            if r["http"] != 200 or r["celdas"] == 0:
                giros_tope = 0          # en esta corrida ya no se intenta otra
                if r["http"] in (401, 403, 429):
                    e["giros_pausa_hasta"] = int(time.time() + GIROS_ENFRIAMIENTO_H * 3600)
                    log(f"Giros: descansan {GIROS_ENFRIAMIENTO_H:g} h. El barrido normal sigue.")
        if e["cursor"] >= len(orden):
            marcar(e, len(orden))
            e["cursor"] = 0
            e["vuelta"] += 1
            e["empezo"] = ahora_iso()
            # para el mapa bastan la vuelta que va corriendo y la anterior
            e["marcas"] = [m for m in e["marcas"] if m[0] >= e["vuelta"] - 1]
            marcar(e)
            ultima_marca = time.time()
            log(f"Vuelta completa a México. Empieza la vuelta {e['vuelta']}")
        idx = orden[e["cursor"]]
        e["cursor"] += 1
        vista_vacia = vacias["celdas"].get(str(idx))
        # una celda que salió vacía no se vuelve a pedir en cada vuelta
        if vista_vacia is not None and e["vuelta"] - vista_vacia < VACIAS_CADA:
            continue
        bb = bbox_de(idx)
        f, c = divmod(idx, COLS)
        cx, cy = LON1 + (c + .5) * CELDA, LAT1 + (f + .5) * CELDA
        envs = ["row", "usa"] if distancia_a_frontera(cx, cy) < FRANJA_GRADOS else ["row"]
        try:
            por_env = {}
            for env in envs:
                if env not in sesiones:
                    sesiones[env] = nueva_sesion(env)
                encontrados, n = {}, 0
                for data in pedir_partiendo(sesiones[env], env, bb, cuenta):
                    lista, n_segs = desconectados(data, env)
                    n += n_segs
                    for r in lista:
                        encontrados[r["id"]] = r
                por_env[env] = (n, list(encontrados.values()))
            fallos = 0
        except Bloqueo as ex:
            log(f"Waze pidió parar ({ex}). Se guarda el avance y se termina.")
            e["cursor"] -= 1
            motivo = "bloqueo"
            break
        except Exception as ex:  # red, JSON roto…: la celda se queda para la siguiente vuelta
            fallos += 1
            log(f"Celda {idx} falló: {str(ex)[:120]}")
            if fallos >= MAX_FALLOS_SEGUIDOS:
                motivo = "demasiados fallos seguidos"
                break
            time.sleep(3)
            continue
        # en la franja manda el servidor que tenga más segmentos en esa celda
        dueno = max(envs, key=lambda v: (por_env[v][0], v == "row"))
        n, lista = por_env[dueno]
        sello = ahora_iso()
        for r in lista:
            r["visto"] = sello
        if n == 0:
            vacias["celdas"][str(idx)] = e["vuelta"]
        else:
            vacias["celdas"].pop(str(idx), None)
        if lista:
            hallazgos[str(idx)] = lista
        else:
            hallazgos.pop(str(idx), None)
        hechas += 1
        if time.time() - ultima_marca >= MARCA_CADA_SEG:
            marcar(e)
            ultima_marca = time.time()
        if hechas % 25 == 0:
            log(f"{hechas} celdas en esta corrida ({cuenta['pet']} peticiones); "
                f"cursor {e['cursor']} de {len(orden)}; sueltos en memoria: "
                f"{sum(len(v) for v in hallazgos.values())}; con giros en rojo: "
                f"{sum(len(v) for v in giros.values())}; lecturas pesadas: {giros_hechos}")
    log(f"Fin de la corrida: {motivo}. {hechas} celdas, {cuenta['pet']} peticiones.")
    marcar(e)
    marcar_g(e)
    if sonda:
        e["giros_sonda"] = sonda
        if sonda["http"] == 200:
            e.pop("giros_pausa_hasta", None)
        log(f"Giros: {giros_hechos} celdas con la lectura pesada en esta corrida; "
            f"va en la {e.get('g_cursor')} de {len(orden)}")
    publicar(e, estados_mx)
    publicar_giros(e, giros, malla)
    escribir_json(AVANCE, {k: v for k, v in e.items() if k != "orden"})
    if MEM_VACIAS:
        escribir_json(MEM_VACIAS, vacias)
    if motivo == "bloqueo" and hechas == 0:
        sys.exit(2)   # que la corrida salga en rojo: Waze no dejó leer nada


if __name__ == "__main__":
    main()
