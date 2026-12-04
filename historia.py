"""Historial de precios por sección (todos los productos de una búsqueda).

Usa los registros diarios que SoloTodo guarda por tienda. Para cada día calcula el precio
"desde" de cada producto (el más barato entre sus tiendas) y, con eso, el más barato,
el promedio, el más caro y la cantidad de productos disponibles en la sección.
"""

import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone

import pricetec as pt

CACHE_FILE = pt.BASE / "cache_historial.json"
URL = ("https://publicapi.solotodo.com/products/{id}/pricing_history/"
       "?timestamp_after={desde}&timestamp_before={hasta}&exclude_unavailable=1")
DIAS_DESCARGA = 365          # se descarga un año completo y se recorta según lo pedido
VIGENCIA = 6 * 3600          # los registros son diarios; basta refrescar cada 6 horas
HUECO_MAXIMO = 3             # días sin registro que se rellenan con el último precio
MAX_PRODUCTOS = 60           # tope de productos por sección para el historial (los más baratos)

_lock = threading.Lock()
_tiendas = {}


def nombres_tiendas():
    if not _tiendas:
        try:
            _tiendas.update({s["id"]: s["name"] for s in pt.http_json("https://publicapi.solotodo.com/stores/")})
        except Exception:
            pt.log.exception("No se pudo obtener la lista de tiendas")
    return _tiendas


def _descargar_producto(pid):
    hasta = datetime.now(timezone.utc) + timedelta(days=1)
    desde = hasta - timedelta(days=DIAS_DESCARGA + 1)
    fmt = "%Y-%m-%dT%H:%M:%SZ"
    data = pt.http_json(URL.format(id=pid, desde=desde.strftime(fmt), hasta=hasta.strftime(fmt)), timeout=60)

    por_dia, tiendas = {}, []
    for item in data:
        ent = item["entity"]
        if ent.get("currency_id", pt.CLP) != pt.CLP or not ent.get("is_visible", True):
            continue
        for reg in item["pricing_history"]:
            if not reg.get("is_available"):
                continue
            dia = reg["timestamp"][:10]
            precio = round(float(reg["offer_price"]))
            por_dia[dia] = min(por_dia.get(dia, precio), precio)
        actual = ent.get("active_registry")
        if actual and actual.get("is_available"):
            tiendas.append({
                "tienda_id": ent["store"],
                "precio": round(float(actual["offer_price"])),
                "precio_normal": round(float(actual["normal_price"])),
                "url": ent.get("external_url", ""),
            })

    # Rellena huecos cortos (días en que SoloTodo no registró la tienda)
    serie = []
    dias = sorted(por_dia.items())
    for i, (dia, precio) in enumerate(dias):
        serie.append([dia, precio])
        if i + 1 < len(dias):
            d0, d1 = date.fromisoformat(dia), date.fromisoformat(dias[i + 1][0])
            if 1 < (d1 - d0).days <= HUECO_MAXIMO + 1:
                serie += [[(d0 + timedelta(days=k)).isoformat(), precio] for k in range(1, (d1 - d0).days)]
    tiendas.sort(key=lambda t: t["precio"])
    return {"t": time.time(), "serie": serie, "tiendas": tiendas}


def historial_productos(pids, forzar=False):
    """{pid: {"serie": [[dia, precio]], "tiendas": [...]}} usando caché en disco."""
    with _lock:
        cache = pt.cargar_json(CACHE_FILE, {})
    faltan = [pid for pid in pids if forzar or pid not in cache or time.time() - cache[pid]["t"] > VIGENCIA]
    if faltan:
        with ThreadPoolExecutor(max_workers=10) as ex:
            resultados = dict(zip(faltan, ex.map(_intentar_descarga, faltan)))
        with _lock:
            cache = pt.cargar_json(CACHE_FILE, {})
            cache.update({pid: r for pid, r in resultados.items() if r is not None})
            pt.guardar_json(CACHE_FILE, cache)
    return {pid: cache[pid] for pid in pids if pid in cache}


def _intentar_descarga(pid):
    try:
        return _descargar_producto(pid)
    except Exception as e:
        pt.log.warning("No se pudo descargar el historial del producto %s: %s", pid, e)
        return None


def historial_seccion(actuales, extra_ids=(), dias=90, forzar=False):
    """Historial diario de la sección.

    actuales: {pid: producto} productos listados hoy (sus precios de hoy se usan para el último punto).
    extra_ids: productos que estuvieron en la sección antes (para no perder los que se agotaron).
    """
    # En secciones grandes se usan los más baratos de hoy (y los últimos que se agotaron)
    baratos = sorted(actuales, key=lambda pid: actuales[pid]["precio"])[:MAX_PRODUCTOS]
    agotados = [pid for pid in extra_ids if pid not in actuales][-MAX_PRODUCTOS // 3:]
    parcial = len(actuales) > MAX_PRODUCTOS
    actuales = {pid: actuales[pid] for pid in baratos}
    pids = list(dict.fromkeys([*baratos, *agotados]))
    datos = historial_productos(pids, forzar)
    corte = (date.today() - timedelta(days=dias)).isoformat()
    hoy = date.today().isoformat()

    por_dia = defaultdict(dict)
    for pid, d in datos.items():
        for dia, precio in d["serie"]:
            if corte <= dia < hoy:
                por_dia[dia][pid] = precio
    por_dia[hoy] = {pid: p["precio"] for pid, p in actuales.items()}

    puntos = []
    for dia in sorted(por_dia):
        precios = por_dia[dia]
        if not precios:
            continue
        valores = sorted(precios.values())
        id_min = min(precios, key=precios.get)
        puntos.append({
            "fecha": dia,
            "min": valores[0],
            "promedio": round(sum(valores) / len(valores)),
            "max": valores[-1],
            "cantidad": len(valores),
            "id_min": id_min,
        })

    tiendas = nombres_tiendas()
    productos = {}
    for pid, d in datos.items():
        serie = [[dia, precio] for dia, precio in d["serie"] if corte <= dia < hoy]
        if pid in actuales:
            serie.append([hoy, actuales[pid]["precio"]])
        productos[pid] = {
            "serie": serie,
            "tiendas": [{**t, "tienda": tiendas.get(t["tienda_id"], f"Tienda {t['tienda_id']}")}
                        for t in d["tiendas"]] if pid in actuales else [],
        }
    return {"dias": dias, "puntos": puntos, "productos": productos, "parcial": parcial, "usados": len(actuales)}
