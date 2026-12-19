"""Baja una celda de prueba sin sesión y guarda cómo vienen los nodos y los segmentos."""
import json, sys, time
import requests

H = {"User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"),
     "Accept": "application/json, text/javascript, */*; q=0.01",
     "Accept-Language": "es-MX,es;q=0.9,en;q=0.8",
     "Referer": "https://www.waze.com/editor", "X-Requested-With": "XMLHttpRequest"}
TODOS = "1,2,3,4,5,6,7,8,9,10,15,16,17,18,19,20,22"
out = {}
s = requests.Session(); s.headers.update(H)
try:
    s.get("https://www.waze.com/editor?env=row", timeout=30)
except Exception as e:
    out["editor"] = repr(e)
for nombre, bbox, tipos in (("gdl_todos", "-103.370000,20.665000,-103.360000,20.672000", TODOS),
                            ("gdl_pocos", "-103.370000,20.665000,-103.360000,20.672000", "1,2,3,4,6,7"),
                            ("celda_006", "-103.420000,20.640000,-103.360000,20.700000", TODOS)):
    time.sleep(8)
    t0 = time.time()
    r = s.get("https://www.waze.com/row-Descartes/app/Features", timeout=60, params={
        "bbox": bbox, "language": "es", "v": "2", "apiV2": "true", "roadTypes": tipos,
        "zoomLevel": "17", "sandbox": "true"})
    d = {"http": r.status_code, "bytes": len(r.content), "seg": round(time.time() - t0, 2)}
    try:
        j = r.json()
    except Exception:
        d["texto"] = r.text[:300]; out[nombre] = d; continue
    d["claves"] = {k: (len(v.get("objects", [])) if isinstance(v, dict) and "objects" in v
                       else (len(v) if isinstance(v, (list, dict)) else v)) for k, v in j.items()}
    segs = (j.get("segments") or {}).get("objects", [])
    nodos = (j.get("nodes") or {}).get("objects", []) if isinstance(j.get("nodes"), dict) else (j.get("nodes") or [])
    d["seg_ej"] = segs[:1]
    d["nodo_ej"] = nodos[:3]
    d["tipos_vistos"] = sorted({x.get("roadType") for x in segs})
    ids_nodo = {n.get("id") for n in nodos}
    d["nodos_de_segs"] = len({x.get(k) for x in segs for k in ("fromNodeID", "toNodeID")})
    d["nodos_faltantes"] = len({x.get(k) for x in segs for k in ("fromNodeID", "toNodeID")} - ids_nodo)
    cuenta = {}
    for x in segs:
        for k in ("fromNodeID", "toNodeID"):
            cuenta.setdefault(x.get(k), []).append(x.get("id"))
    # nodos con un solo segmento en la respuesta: ¿qué dice su segIDs?
    solos = [n for n in nodos if len(cuenta.get(n.get("id"), [])) == 1]
    d["nodos_con_un_seg_en_respuesta"] = len(solos)
    d["de_esos_segIDs_largo"] = {}
    for n in solos:
        L = len(n.get("segIDs") or [])
        d["de_esos_segIDs_largo"][str(L)] = d["de_esos_segIDs_largo"].get(str(L), 0) + 1
    con = j.get("connections")
    d["connections_ej"] = dict(list(con.items())[:2]) if isinstance(con, dict) else con
    # candidatos a desconectado: los dos nodos solo lo tienen a él
    por_id = {n.get("id"): n for n in nodos}
    desc = [x.get("id") for x in segs
            if all(len((por_id.get(x.get(k)) or {}).get("segIDs") or [0, 0]) == 1 for k in ("fromNodeID", "toNodeID"))]
    d["desconectados"] = desc[:20]; d["n_desconectados"] = len(desc)
    out[nombre] = d
json.dump(out, open("muestra.json", "w"), ensure_ascii=False, indent=1)
print(json.dumps({k: {a: b for a, b in v.items() if a in ("http", "bytes", "seg", "claves", "n_desconectados")} if isinstance(v, dict) else v for k, v in out.items()}, ensure_ascii=False))
