"""Prueba: ¿la lectura sin sesión trae los giros permitidos? ¿Cómo se ve un segmento sin salida o sin entrada?"""
import json, time, collections
import requests

H = {"User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"),
     "Accept": "application/json, text/javascript, */*; q=0.01",
     "Accept-Language": "es-MX,es;q=0.9,en;q=0.8",
     "Referer": "https://www.waze.com/editor", "X-Requested-With": "XMLHttpRequest"}
TODOS = "1,2,3,4,5,6,7,8,9,10,15,16,17,18,19,20,22"
ESCANER = "1,2,3,4,6,7,8,15,17,20,22"
MANEJABLES = {1, 2, 3, 4, 6, 7, 8, 15, 17, 20, 22}
REF = {"ejemplo": {"bbox": [-100.51, 25.78, -100.45, 25.84], "mps": [[394840775, "5", 1], [234900816, "5", 0], [234900821, "20", 0], [234900821, "5", 0], [234900816, "20", 0]]}, "saltillo": {"bbox": [-101.05, 25.36, -100.99, 25.42], "mps": [[299299985, "20", 0], [299299985, "20", 0], [453449751, "20", 0], [299299985, "20", 0], [299299985, "20", 0], [299299985, "20", 0], [299299985, "20", 0], [299299985, "20", 0], [453449751, "20", 0], [299299985, "20", 0], [453449751, "20", 0], [198177006, "20", 0], [253369962, "5", 0], [198177006, "20", 0], [253369962, "5", 0], [198177006, "20", 0], [198177006, "20", 0], [253369962, "5", 0], [198177006, "20", 0], [198177006, "20", 0], [198177006, "20", 0], [253369962, "5", 0]]}}
EJEMPLO = 234900821
out = {}
s = requests.Session(); s.headers.update(H)
try:
    s.get("https://www.waze.com/editor?env=row", timeout=30)
except Exception as e:
    out["editor"] = repr(e)


def pedir(bbox, tipos, extra=None):
    time.sleep(8)
    p = {"bbox": ",".join(f"{v:.6f}" for v in bbox), "language": "es", "v": "2", "apiV2": "true",
         "roadTypes": tipos, "zoomLevel": "17", "sandbox": "true"}
    p.update(extra or {})
    t0 = time.time()
    r = s.get("https://www.waze.com/row-Descartes/app/Features", timeout=90, params=p)
    d = {"http": r.status_code, "bytes": len(r.content), "seg": round(time.time() - t0, 2)}
    try:
        j = r.json()
    except Exception:
        d["texto"] = r.text[:200]; return d, None
    d["claves"] = {k: (len(v.get("objects", [])) if isinstance(v, dict) and "objects" in v
                       else (len(v) if isinstance(v, (list, dict)) else v)) for k, v in j.items()}
    return d, j


def analizar(j):
    segs = {x["id"]: x for x in (j.get("segments") or {}).get("objects", [])}
    nodos = {n["id"]: n for n in (j.get("nodes") or {}).get("objects", [])}
    con = j.get("connections") or {}
    clases = collections.Counter()
    entra = collections.defaultdict(set)     # "segD" -> de dónde se puede llegar
    sale = collections.defaultdict(set)
    for k, dest in con.items():
        if not isinstance(dest, dict):
            clases["llave_no_dict:" + type(dest).__name__] += 1; continue
        for t, v in dest.items():
            clases[type(v).__name__ + (":" + str(v) if isinstance(v, bool) else "")] += 1
            if v is False or v is None:
                continue
            sale[k].add(t); entra[t].add(k)
    def puede_salir_de(t, nodo):      # ¿se puede manejar por t alejándose del nodo?
        return (t.get("fromNodeID") == nodo and t.get("fwdDirection")) or (t.get("toNodeID") == nodo and t.get("revDirection"))
    def puede_llegar_a(t, nodo):
        return (t.get("toNodeID") == nodo and t.get("fwdDirection")) or (t.get("fromNodeID") == nodo and t.get("revDirection"))
    hallazgos = {}
    cuenta = collections.Counter()
    for sid, x in segs.items():
        if x.get("roadType") not in MANEJABLES:
            continue
        marcas = []
        for d, activo in (("f", x.get("fwdDirection")), ("r", x.get("revDirection"))):
            if not activo:
                continue
            n_sal = x.get("toNodeID") if d == "f" else x.get("fromNodeID")
            n_ent = x.get("fromNodeID") if d == "f" else x.get("toNodeID")
            for tipo, nid in (("salida", n_sal), ("entrada", n_ent)):
                nodo = nodos.get(nid)
                if not nodo or nodo.get("partial") or not isinstance(nodo.get("segIDs"), list):
                    cuenta["nodo_parcial_o_ausente"] += 1; continue
                otros = [segs[o] for o in nodo["segIDs"] if o != sid and o in segs and segs[o].get("roadType") in MANEJABLES]
                if tipo == "salida":
                    if not any(puede_salir_de(o, nid) for o in otros):
                        continue          # no hay por dónde seguir: calle cerrada, no es error de giros
                    if not {t for t in sale.get(f"{sid}{d}", ()) if not t.startswith(str(sid))}:
                        marcas.append("S" + d)
                else:
                    if not any(puede_llegar_a(o, nid) for o in otros):
                        continue
                    if not {k for k in entra.get(f"{sid}{d}", ()) if not k.startswith(str(sid))}:
                        marcas.append("E" + d)
        if marcas:
            hallazgos[sid] = marcas
            for m in marcas:
                cuenta[m[0]] += 1
            cuenta["rt%s" % x.get("roadType")] += 1
    return segs, nodos, con, sale, entra, hallazgos, dict(cuenta), dict(clases)


# 1) ¿de qué depende que vengan los giros?
chico = [-100.4815, 25.7890, -100.4735, 25.7965]
for nombre, tipos, extra in (("chico_todos", TODOS, None), ("chico_escaner", ESCANER, None),
                             ("chico_sin_peatonales", "1,2,3,4,6,7,8,15,17,18,19,20,22", None),
                             ("chico_escaner_mas_5", ESCANER + ",5", None)):
    d, j = pedir(chico, tipos, extra)
    if j is not None:
        con = j.get("connections") or {}
        d["connections"] = len(con)
        if nombre == "chico_todos":
            segs, nodos, con, sale, entra, hall, cuenta, clases = analizar(j)
            x = segs.get(EJEMPLO)
            d["clases_de_valor"] = clases
            d["ejemplo"] = x
            if x:
                det = {}
                for nid in (x.get("fromNodeID"), x.get("toNodeID")):
                    n = nodos.get(nid) or {}
                    det[str(nid)] = {"nodo": {k: v for k, v in n.items() if k != "geometry"},
                                     "segs": [[o, (segs.get(o) or {}).get("roadType"), (segs.get(o) or {}).get("fwdDirection"),
                                               (segs.get(o) or {}).get("revDirection"), (segs.get(o) or {}).get("fromNodeID"),
                                               (segs.get(o) or {}).get("toNodeID")] for o in (n.get("segIDs") or [])]}
                d["nodos_del_ejemplo"] = det
                vec = {o for nid in (x.get("fromNodeID"), x.get("toNodeID")) for o in ((nodos.get(nid) or {}).get("segIDs") or [])}
                d["giros_de_la_zona"] = {k: v for k, v in con.items() if int(k[:-1]) in vec}
                d["ejemplo_marcas"] = hall.get(EJEMPLO)
                d["vecinos_marcas"] = {str(o): hall.get(o) for o in vec if o in hall}
            d["hallazgos_chico"] = {str(k): v for k, v in list(hall.items())[:40]}; d["cuenta"] = cuenta
    out[nombre] = d

# 2) celdas completas, contra los MPs de giros que Waze ya tiene ahí
for nombre, info in REF.items():
    d, j = pedir(info["bbox"], TODOS)
    if j is not None:
        segs, nodos, con, sale, entra, hall, cuenta, clases = analizar(j)
        d["connections"] = len(con); d["clases_de_valor"] = clases; d["cuenta"] = cuenta
        d["n_hallazgos"] = len(hall)
        man = [x for x in segs.values() if x.get("roadType") in MANEJABLES]
        d["manejables"] = len(man)
        mp_ab = {m[0]: [] for m in info["mps"] if m[2] == 0}
        for m in info["mps"]:
            if m[2] == 0: mp_ab[m[0]].append(m[1])
        d["mps_abiertos"] = {str(k): {"mp": v, "yo": hall.get(k), "en_respuesta": k in segs,
                                      "rt": (segs.get(k) or {}).get("roadType")} for k, v in mp_ab.items()}
        mp_ce = {m[0] for m in info["mps"] if m[2] != 0}
        d["mps_cerrados_que_yo_marco"] = [k for k in mp_ce if k in hall]
        d["mps_cerrados"] = len(mp_ce)
        d["mios_sin_mp"] = len([k for k in hall if k not in mp_ab])
        ej = []
        for sid, marcas in hall.items():
            if sid in mp_ab: continue
            x = segs[sid]; c = (x.get("geometry") or {}).get("coordinates") or [[0, 0]]
            m = c[len(c) // 2]
            ej.append([sid, x.get("roadType"), marcas, round(m[0], 5), round(m[1], 5), x.get("length"),
                       1 if x.get("fwdDirection") else 0, 1 if x.get("revDirection") else 0,
                       (x.get("updatedOn") or x.get("createdOn") or 0) // 1000, x.get("junctionID"),
                       len((nodos.get(x.get("fromNodeID")) or {}).get("segIDs") or []),
                       len((nodos.get(x.get("toNodeID")) or {}).get("segIDs") or [])])
        d["ejemplos"] = ej[:150]
        d["por_marcas"] = dict(collections.Counter("+".join(v) for v in hall.values()))
    out[nombre] = d

json.dump(out, open("muestra2.json", "w"), ensure_ascii=False)
print(json.dumps({k: {kk: vv for kk, vv in v.items() if kk in ("http", "bytes", "connections", "cuenta", "n_hallazgos")}
                  if isinstance(v, dict) else v for k, v in out.items()}, ensure_ascii=False))
