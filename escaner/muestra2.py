"""Prueba temporal: corre la detección real del escáner sobre dos celdas conocidas."""
import sys, os, json, collections
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import escanear as E

REF = {"ejemplo": [-100.51, 25.78, -100.45, 25.84], "saltillo": [-101.05, 25.36, -100.99, 25.42]}
out = {"tipos_pedidos": E.TIPOS_PEDIDOS}
s = E.nueva_sesion("row")
for nombre, bbox in REF.items():
    try:
        data = E.pedir(s, "row", bbox)
    except Exception as ex:
        out[nombre] = {"error": repr(ex)[:300]}; continue
    g = E.giros_en_rojo(data, "row")
    d, n = E.desconectados(data, "row")
    con = data.get("connections") or {}
    dicts, falsos, llaves = [], [], collections.Counter()
    for o, dest in con.items():
        for t, v in (dest.items() if isinstance(dest, dict) else []):
            if isinstance(v, dict):
                llaves["+".join(sorted(v))] += 1
                if len(dicts) < 8: dicts.append([o, t, v])
            elif v is False and len(falsos) < 8:
                falsos.append([o, t])
    out[nombre] = {"segmentos": n, "connections": len(con), "desconectados": len(d),
                   "giros": [[r["id"], r["rt"], r["que"], r["lon"], r["lat"], r["edo"], r["ciu"], r["nom"], r["ed"], r["ef"], r["m"]] for r in g],
                   "llaves_de_los_dict": dict(llaves), "dicts": dicts, "falsos": falsos}
json.dump(out, open("muestra2.json", "w"), ensure_ascii=False)
print(json.dumps({k: (len(v.get("giros", [])) if isinstance(v, dict) else v) for k, v in out.items()}))
