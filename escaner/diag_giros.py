"""Diagnóstico de una sola vez: ¿qué le contesta Waze al escáner en una celda, y en qué
se diferencia de lo que se ve en el navegador? Solo lee e imprime; no guarda nada.

Uso: python escaner/diag_giros.py [celda] [ids de segmento separados por coma]
"""
import collections
import json
import sys
import time

import requests

import escanear as E

CELDA = int(sys.argv[1]) if len(sys.argv) > 1 else 128914
MUESTRA = [int(x) for x in (sys.argv[2] if len(sys.argv) > 2 else
                            "184177108,482609572,485862031,176940898,177144904").split(",")]
bb = E.bbox_de(CELDA)
PARAMS = {"bbox": ",".join(f"{v:.6f}" for v in bb), "language": "es", "v": "2", "apiV2": "true",
          "roadTypes": E.TIPOS_TODOS, "zoomLevel": "17", "sandbox": "true"}


def forma(v):
    if isinstance(v, dict):
        return "obj{" + ",".join(sorted(v)) + "}" + ("/nav=" + str(v.get("navigable")) if "navigable" in v else "")
    return repr(v)


def analizar(nombre, r):
    print(f"\n===== {nombre}")
    print("http", r.status_code, "| bytes", len(r.content), "| tipo", r.headers.get("content-type"),
          "| codificación", r.headers.get("content-encoding"), "| servidor", r.headers.get("server"))
    texto = r.text
    print("empieza:", texto[:160].replace("\n", " "))
    bajo = texto[:400].lower()
    print("¿dispararía 'celda muy grande'?", r.status_code == 400 or "exceed" in bajo or "maximum" in bajo)
    try:
        d = r.json()
    except ValueError as ex:
        print("NO es JSON:", ex)
        return None
    print("claves:", {k: (len(v.get("objects", v)) if isinstance(v, dict) else (len(v) if isinstance(v, list) else v))
                      for k, v in d.items()})
    segs = {s.get("id"): s for s in E.objetos(d, "segments")}
    nodos = E.objetos(d, "nodes")
    con = d.get("connections") or {}
    formas = collections.Counter()
    pares = 0
    for o, ds in con.items():
        if isinstance(ds, dict):
            for _dd, v in ds.items():
                formas[forma(v)] += 1
                pares += 1
        else:
            formas["DESTINOS " + type(ds).__name__] += 1
    print("segmentos", len(segs), "| nodos", len(nodos), "| nodos parciales", sum(1 for n in nodos if n.get("partial")),
          "| claves en connections", len(con), "| giros listados", pares)
    print("formas de los giros:", formas.most_common(8))
    print("ejemplo de claves:", list(con)[:4])
    rojos = E.giros_en_rojo(d, "row")
    print("giros_en_rojo() marca", len(rojos), "| por 'que'", collections.Counter(x["que"] for x in rojos))
    marcados = {x["id"] for x in rojos}
    for sid in MUESTRA:
        s = segs.get(sid)
        if not s:
            print(" ", sid, "NO vino")
            continue
        sale = {k: {a: forma(b) for a, b in list(v.items())[:3]} for k, v in con.items()
                if k[:-1] == str(sid) and isinstance(v, dict)}
        llega = sum(1 for k, v in con.items() if isinstance(v, dict) for a in v if a[:-1] == str(sid))
        print(" ", sid, "marcado" if sid in marcados else "limpio", "| rt", s.get("roadType"), "f", s.get("fwdDirection"),
              "r", s.get("revDirection"), "| nodos", s.get("fromNodeID"), s.get("toNodeID"), "| sale:", json.dumps(sale)[:260],
              "| le llegan", llega)
    return marcados


print("celda", CELDA, "bbox", PARAMS["bbox"])
# 1) igual que el escáner: su sesión (cookies del editor en modo práctica) y sus cabeceras
s = E.nueva_sesion("row")
print("cookies de la sesión del escáner:", sorted(s.cookies.keys()))
print("cabeceras del escáner:", {k: v[:60] for k, v in E.HEADERS.items()})
a = analizar("1) como el escáner", s.get(E.ENDPOINTS["row"], params=PARAMS, timeout=120))
time.sleep(10)
# 2) sin cookies y con cabeceras de navegador
nav = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
                     "Chrome/131.0.0.0 Safari/537.36",
       "Accept": "application/json", "Accept-Language": "es-MX,es;q=0.9",
       "Referer": "https://www.waze.com/es-419/editor?env=row"}
b = analizar("2) sin cookies, cabeceras de navegador", requests.get(E.ENDPOINTS["row"], params=PARAMS, headers=nav, timeout=120))
if a is not None and b is not None:
    print("\nmarcados como el escáner", len(a), "| sin cookies", len(b), "| en los dos", len(a & b))
