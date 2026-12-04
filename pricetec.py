"""PriceTec: vigila secciones de SoloTodo y avisa con notificaciones de Windows.

Una "sección" es una búsqueda filtrada de cualquier categoría de SoloTodo, por ejemplo
"Tarjetas de video · RTX 5080" o "Monitores · 27\" · 144 Hz o más". Para cada sección se
puede avisar cuando cambia el precio de un producto, cuando aparece uno nuevo y cuando uno
se queda sin stock (sale de la lista).

Uso:
    python pricetec.py              Revisa una vez (lo usa el Programador de tareas)
    python pricetec.py --loop       Revisa cada N minutos (ver config.json) hasta cerrar
    python pricetec.py --lista      Muestra los productos y precios actuales de cada sección
    python pricetec.py --test       Envía una notificación de prueba

La interfaz gráfica está en interfaz.py (o doble clic en PriceTec.pyw).
"""

import argparse
import base64
import copy
import csv
import hashlib
import html
import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from urllib.parse import urlencode
from xml.sax.saxutils import escape

BASE = Path(__file__).resolve().parent
CONFIG_FILE = BASE / "config.json"
ESTADO_FILE = BASE / "estado.json"
HISTORIAL_FILE = BASE / "historial.csv"
LOG_FILE = BASE / "pricetec.log"
LOCK_FILE = BASE / ".pricetec.lock"
META_FILE = BASE / "cache_categorias.json"
CARAC_FILE = BASE / "cache_caracteristicas.json"

API = "https://publicapi.solotodo.com"
CLP = 1  # id de moneda peso chileno en SoloTodo
MAX_TOASTS = 6  # si hay más avisos que esto, se agrupan en una sola notificación
VIGENCIA_META = 24 * 3600
CATEGORIAS_OCULTAS = {52}  # "-- Sin categoría relevante --"

AVISOS = ("cambios_precio", "nuevas", "sin_stock")
CONFIG_DEFECTO = {"secciones": [], "intervalo_minutos": 30, "cambio_minimo_clp": 1}

HISTORIAL_COLUMNAS = ["fecha", "evento", "id", "nombre", "precio_anterior", "precio", "detalle", "url",
                      "seccion", "seccion_nombre"]

# Qué aviso controla cada tipo de evento
AVISO_DE = {"baja": "cambios_precio", "sube": "cambios_precio", "nueva": "nuevas", "vuelve": "nuevas",
            "sin_stock": "sin_stock", "seccion": None}

log = logging.getLogger("pricetec")


# ---------------------------------------------------------------- Utilidades

def configurar_log():
    if log.handlers:
        return
    log.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s  %(message)s", "%Y-%m-%d %H:%M:%S")
    fh = logging.FileHandler(LOG_FILE, encoding="utf-8")
    fh.setFormatter(fmt)
    log.addHandler(fh)
    if sys.stdout is not None:  # pythonw no tiene consola
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sh = logging.StreamHandler(sys.stdout)
        sh.setFormatter(fmt)
        log.addHandler(sh)


def cargar_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def guardar_json(path, data):
    tmp = path.with_suffix(f".{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def clp(valor):
    return "$" + f"{valor:,.0f}".replace(",", ".")


def nombre_corto(nombre):
    return nombre.split(" [")[0]  # quita el código de modelo entre corchetes


def modelo_corto(nombre):
    for prefijo in ("NVIDIA GeForce ", "NVIDIA ", "AMD Radeon ", "AMD ", "Intel "):
        if nombre.startswith(prefijo):
            return nombre[len(prefijo):]
    return nombre


@contextmanager
def bloqueo(espera=120):
    """Evita que la tarea programada y la interfaz revisen al mismo tiempo."""
    limite = time.time() + espera
    while True:
        try:
            fd = os.open(LOCK_FILE, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            break
        except FileExistsError:
            try:
                if time.time() - LOCK_FILE.stat().st_mtime > 600:  # bloqueo huérfano
                    LOCK_FILE.unlink(missing_ok=True)
                    continue
            except FileNotFoundError:
                continue
            if time.time() > limite:
                raise RuntimeError("Hay otra revisión en curso; intenta de nuevo en un momento.")
            time.sleep(1)
    try:
        yield
    finally:
        os.close(fd)
        LOCK_FILE.unlink(missing_ok=True)


# ---------------------------------------------------------------- Filtros y secciones

def normalizar_filtros(filtros):
    """{nombre: [valores]} con claves y valores ordenados, sin vacíos."""
    limpio = {}
    for k, v in (filtros or {}).items():
        valores = sorted({str(x) for x in (v if isinstance(v, list) else [v]) if str(x) != ""})
        if valores:
            limpio[k] = valores
    return dict(sorted(limpio.items()))


def query_filtros(filtros):
    return urlencode([(k, v) for k, vs in normalizar_filtros(filtros).items() for v in vs])


def id_seccion(categoria, filtros):
    clave = f"{int(categoria)}?{query_filtros(filtros)}"
    return hashlib.sha1(clave.encode()).hexdigest()[:10]


def nueva_seccion(categoria, filtros, nombre=None, **avisos):
    filtros = normalizar_filtros(filtros)
    s = {
        "id": id_seccion(categoria, filtros),
        "categoria": int(categoria),
        "filtros": filtros,
        "nombre": nombre or nombre_seccion(categoria, filtros),
        "agregada": datetime.now().isoformat(timespec="minutes"),
    }
    s.update({a: bool(avisos.get(a, True)) for a in AVISOS})
    return s


def cargar_config():
    cfg = copy.deepcopy(CONFIG_DEFECTO)
    cfg.update(cargar_json(CONFIG_FILE, {}))
    return cfg


def guardar_config(cfg):
    guardar_json(CONFIG_FILE, cfg)


# ---------------------------------------------------------------- SoloTodo: metadatos

_lock_meta = threading.Lock()


def http_json(url, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": "PriceTec/1.0", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def _meta(clave, descargar):
    """Metadatos que cambian poco (categorías y filtros), guardados en disco por 24 horas."""
    with _lock_meta:
        meta = cargar_json(META_FILE, {})
        item = meta.get(clave)
        if item and time.time() - item["t"] < VIGENCIA_META:
            return item["data"]
    try:
        data = descargar()
    except Exception:
        if item:  # sin conexión: usa lo último que se descargó
            return item["data"]
        raise
    with _lock_meta:
        meta = cargar_json(META_FILE, {})
        meta[clave] = {"t": time.time(), "data": data}
        guardar_json(META_FILE, meta)
    return data


def categorias():
    def descargar():
        return [{"id": c["id"], "nombre": c["name"], "slug": c["slug"],
                 "plantilla": c.get("short_description_template") or ""}
                for c in http_json(f"{API}/categories/") if c["id"] not in CATEGORIAS_OCULTAS]
    return _meta("categorias", descargar)


def categoria(cat_id):
    return next((c for c in categorias() if c["id"] == int(cat_id)),
                {"id": int(cat_id), "nombre": f"Categoría {cat_id}", "slug": "", "plantilla": ""})


def filtros_categoria(cat_id):
    """Filtros de la categoría: los de SoloTodo más los que calcula PriceTec (p. ej. Dolby Atmos)."""
    grupos = [{"titulo": g["titulo"], "filtros": list(g["filtros"])} for g in _filtros_solotodo(cat_id)]
    for clave, c in filtros_propios(cat_id).items():
        filtro = {"nombre": clave, "titulo": c["titulo"], "tipo": "bool", "opciones": [], "nota": c["nota"]}
        grupo = next((g for g in grupos if g["titulo"] == c["grupo"]), grupos[0] if grupos else None)
        if grupo:
            grupo["filtros"].append(filtro)
        else:
            grupos.append({"titulo": c["grupo"], "filtros": [filtro]})
    return grupos


def _filtros_solotodo(cat_id):
    """Filtros de la categoría tal como los muestra SoloTodo: [{titulo, filtros: [...]}]."""
    def descargar():
        layouts = http_json(f"{API}/category_specs_form_layouts/?category={int(cat_id)}")
        # SoloTodo tiene un diseño por sitio; el principal va primero y los demás aportan
        # los filtros que le faltan (p. ej. Curvatura o Relación de aspecto en monitores).
        layouts.sort(key=lambda l: (l.get("website") != 1, l.get("website") or 99))
        grupos, vistos = {}, set()
        for layout in layouts:
            for fs in layout.get("fieldsets", []):
                for f in fs["filters"]:
                    if f.get("country") not in (None, 1):
                        continue
                    choices = f.get("choices")
                    if choices is None and f["type"] != "exact":
                        continue  # rangos numéricos libres (sin opciones): no soportados
                    clave_titulo = (fs["label"], f["label"].strip("¿?").lower())
                    if f["name"] in vistos or clave_titulo in vistos:
                        continue
                    vistos |= {f["name"], clave_titulo}
                    grupos.setdefault(fs["label"], []).append({
                        "nombre": f["name"], "titulo": f["label"],
                        "tipo": "bool" if choices is None else f["type"],
                        "opciones": [{"id": str(c["id"]), "nombre": c["name"], "valor": c.get("value")}
                                     for c in choices or []],
                    })
        return [{"titulo": t, "filtros": fs} for t, fs in grupos.items()]
    return _meta(f"filtros2_{int(cat_id)}", descargar)


# ---------------------------------------------------------------- Filtros propios
# Datos que SoloTodo no tiene como filtro, pero que las tiendas mencionan en sus publicaciones.
# Un producto "tiene" la característica si la menciona (sin negarla) al menos `umbral` de sus
# publicaciones: así se descartan las tiendas que copian textos de otros modelos.

CARACTERISTICAS = {
    "pt_atmos": {
        "titulo": "¿Dolby Atmos?",
        "nota": "Según las descripciones de las tiendas (SoloTodo no tiene este dato)",
        "categorias": {25},  # Equipos de audio
        "grupo": "General",
        "patron": re.compile(r"\batmos\b", re.I),
        "umbral": 0.15,
    },
}
CARAC_VIGENCIA = 14 * 86400   # las publicaciones cambian poco; se revisan cada dos semanas
_NEG_ANTES = re.compile(r"\b(no|sin|ni|not|without)\b[^.;:|*]{0,40}$", re.I)   # "sin Dolby Atmos"
_NEG_DESPUES = re.compile(r"^[^.;|*\n]{0,25}?:\s*no\b", re.I)                    # "Dolby Atmos: No"
_lock_carac = threading.Lock()
_precalentando = set()


def filtros_propios(cat_id):
    return {k: c for k, c in CARACTERISTICAS.items() if int(cat_id) in c["categorias"]}


def _menciona(patron, texto):
    for m in patron.finditer(texto):
        if _NEG_ANTES.search(texto[max(0, m.start() - 60):m.start()]) or \
           _NEG_DESPUES.search(texto[m.end():m.end() + 30]):
            continue
        return True
    return False


def _textos_tiendas(pids):
    """{pid: [nombre + descripción de cada publicación en tiendas]}."""
    def lote(chunk):
        out, pagina = {pid: [] for pid in chunk}, 1
        q = "&".join(f"products={pid}" for pid in chunk)
        while True:
            data = http_json(f"{API}/entities/?{q}&page_size=200&page={pagina}", timeout=60)
            for e in data["results"]:
                prod = e.get("product")
                pid = str(prod["id"] if isinstance(prod, dict) else prod).rstrip("/").split("/")[-1]
                out.setdefault(pid, []).append(f"{e.get('name') or ''} {e.get('description') or ''}")
            if not data.get("next"):
                return out
            pagina += 1

    textos = {}
    with ThreadPoolExecutor(max_workers=6) as ex:
        for parte in ex.map(lote, [pids[i:i + 50] for i in range(0, len(pids), 50)]):
            textos.update(parte)
    return textos


def caracteristica(clave, pids, solo_cache=False):
    """{pid: True/False}. Con solo_cache no descarga nada (omite los productos aún sin revisar)."""
    c = CARACTERISTICAS[clave]
    with _lock_carac:
        cache = cargar_json(CARAC_FILE, {}).get(clave, {})
    ahora = time.time()
    faltan = [pid for pid in pids if pid not in cache or ahora - cache[pid][2] > CARAC_VIGENCIA]
    if faltan and not solo_cache:
        textos = _textos_tiendas(faltan)
        nuevos = {pid: [sum(_menciona(c["patron"], t) for t in textos.get(pid, [])), len(textos.get(pid, [])), ahora]
                  for pid in faltan}
        with _lock_carac:
            todo = cargar_json(CARAC_FILE, {})
            todo.setdefault(clave, {}).update(nuevos)
            guardar_json(CARAC_FILE, todo)
        cache = {**cache, **nuevos}
    return {pid: cache[pid][1] > 0 and cache[pid][0] / cache[pid][1] >= c["umbral"] for pid in pids if pid in cache}


def _precalentar(clave, pids):
    """Revisa en segundo plano los productos que faltan, para mostrar conteos la próxima vez."""
    with _lock_carac:
        if clave in _precalentando:
            return
        _precalentando.add(clave)

    def tarea():
        try:
            caracteristica(clave, pids)
        except Exception:
            log.exception("No se pudo revisar %s", clave)
        finally:
            with _lock_carac:
                _precalentando.discard(clave)
    threading.Thread(target=tarea, daemon=True).start()


def aplicar_filtros_propios(cat_id, filtros, productos, aggs):
    """Agrega los conteos de los filtros propios a aggs y deja solo los productos que cumplen."""
    for clave in filtros_propios(cat_id):
        pids = list(productos)
        valor = (filtros.get(clave) or [None])[0]
        tiene = caracteristica(clave, pids, solo_cache=valor is None)
        if valor is None and len(tiene) < len(pids):
            _precalentar(clave, pids)
        else:
            si = sum(tiene.values())
            aggs[clave] = [{"id": "1", "doc_count": si}, {"id": "0", "doc_count": len(tiene) - si}]
        if valor is not None:
            productos = {pid: p for pid, p in productos.items() if tiene.get(pid, False) == (valor == "1")}
    return productos


def nombre_seccion(cat_id, filtros):
    """Nombre legible para una búsqueda, por ejemplo 'Monitores · 27" · 144 Hz o más'."""
    filtros = normalizar_filtros(filtros)
    definiciones = [f for g in filtros_categoria(cat_id) for f in g["filtros"]]
    partes, de_modelo = [], False
    for f in definiciones:
        n = f["nombre"]
        nombres = {o["id"]: o["nombre"] for o in f["opciones"]}
        if f["tipo"] == "bool" and n in filtros:
            titulo = f["titulo"].strip("¿?")
            partes.append(titulo if filtros[n][0] == "1" else f"Sin {titulo}")
        elif f["tipo"] == "exact" and n in filtros:
            valores = [modelo_corto(nombres.get(v, v)) for v in filtros[n]]
            titulo = f["titulo"].strip("¿?")
            if set(valores) <= {"Si", "Sí", "No"}:  # filtros sí/no como Curvatura
                valores = [titulo if v != "No" else f"Sin {titulo.lower()}" for v in valores]
            partes.append(" / ".join(valores))
            de_modelo |= f["titulo"].lower().startswith("modelo")
        elif f["tipo"] in ("gte", "range", "lte"):
            mn = nombres.get(filtros.get(f"{n}_min", [None])[0])
            mx = nombres.get(filtros.get(f"{n}_max", [None])[0])
            if mn and mx:
                partes.append(mn if mn == mx else f"{mn} a {mx}")
            elif mn:
                partes.append(f"{mn} o más")
            elif mx:
                partes.append(f"hasta {mx}")
    conocidos = {f["nombre"] for f in definiciones} | {f["nombre"] + s for f in definiciones for s in ("_min", "_max")}
    partes += [f"{k}={','.join(v)}" for k, v in filtros.items() if k not in conocidos]
    cat = categoria(cat_id)["nombre"]
    if not partes:
        return cat
    if de_modelo:
        return " · ".join(partes)
    return f"{cat} · " + " · ".join(partes)


_IF = re.compile(r"\{\{#\s*if\s+([\w.]+)\s*\}\}((?:(?!\{\{#\s*if).)*?)\{\{/if\}\}", re.S)


def descripcion(plantilla, specs):
    """Interpreta la plantilla corta de SoloTodo (estilo Handlebars) con las especificaciones."""
    if not plantilla:
        return ""
    texto, previo = plantilla, None
    while texto != previo:
        previo = texto

        def condicional(m):
            partes = re.split(r"\{\{\s*else\s*\}\}", m.group(2), maxsplit=1)
            return partes[0] if specs.get(m.group(1)) else (partes[1] if len(partes) > 1 else "")
        texto = _IF.sub(condicional, texto)

    def valor(m):
        v = specs.get(m.group(1))
        return "" if v is None or v is False else str(v)
    texto = re.sub(r"\{\{\{?\s*([\w.]+)\s*\}?\}\}", valor, texto)
    texto = html.unescape(re.sub(r"<[^>]+>", " ", texto))
    texto = re.sub(r"\s+", " ", texto).strip()
    return re.sub(r"(\s*/\s*)+$", "", texto)


# ---------------------------------------------------------------- SoloTodo: búsqueda

def buscar(cat_id, filtros, max_paginas=25, con_specs=False):
    """Productos de una búsqueda filtrada, ordenados por precio.

    Devuelve {"cantidad", "productos": {id: {...}}, "aggs", "completo", "specs" (opcional)}.
    """
    plantilla = categoria(cat_id)["plantilla"]
    filtros = normalizar_filtros(filtros)
    q = query_filtros({k: v for k, v in filtros.items() if k not in CARACTERISTICAS})
    if filtros_propios(cat_id):
        max_paginas = max(max_paginas, 25)  # los filtros propios necesitan la lista completa
    productos, specs_por_id, vistos, pagina, aggs, total = {}, {}, 0, 1, {}, 0
    while pagina <= max_paginas:
        url = f"{API}/categories/{int(cat_id)}/browse/?page_size=200&page={pagina}&ordering=offer_price_usd"
        data = http_json(url + (f"&{q}" if q else ""), timeout=45)
        if pagina == 1:
            total, aggs = data["count"], data.get("aggs", {})
        for bucket in data["results"]:
            for entry in bucket["product_entries"]:
                vistos += 1
                p = entry["product"]
                precio = next((x for x in entry["metadata"]["prices_per_currency"] if x["currency_id"] == CLP), None)
                if precio is None:
                    continue
                pid = str(p["id"])
                productos[pid] = {
                    "nombre": p["name"],
                    "marca": (p.get("brand") or {}).get("name", ""),
                    "precio": round(float(precio["offer_price"])),
                    "precio_normal": round(float(precio["normal_price"])),
                    "url": f"https://www.solotodo.cl/products/{p['id']}-{p['slug']}",
                    "imagen": p.get("picture_url", ""),
                    "descripcion": descripcion(plantilla, p.get("specs") or {}),
                }
                if con_specs:
                    specs_por_id[pid] = p.get("specs") or {}
        if vistos >= data["count"] or not data["results"]:
            break
        pagina += 1
    completo = vistos >= total
    con_propios = any(k in CARACTERISTICAS for k in filtros)
    productos = aplicar_filtros_propios(cat_id, filtros, productos, aggs)
    cantidad = len(productos) if completo or con_propios else total
    r = {"cantidad": cantidad, "productos": productos, "aggs": aggs, "completo": completo}
    if con_specs:
        r["specs"] = {pid: sp for pid, sp in specs_por_id.items() if pid in productos}
    return r


# ---------------------------------------------------------------- Comparación

def comparar(antes, ahora, cfg, vistos):
    eventos = []
    minimo = cfg["cambio_minimo_clp"]
    for pid, p in ahora.items():
        if pid not in antes:
            eventos.append({"tipo": "vuelve" if pid in vistos else "nueva", "id": pid, **p})
        else:
            viejo = antes[pid]["precio"]
            if abs(p["precio"] - viejo) >= minimo:
                eventos.append({"tipo": "baja" if p["precio"] < viejo else "sube", "id": pid, "anterior": viejo, **p})
    for pid, p in antes.items():
        if pid not in ahora:
            eventos.append({"tipo": "sin_stock", "id": pid, **p})
    return eventos


def texto_evento(e):
    nombre = nombre_corto(e["nombre"])
    seccion = e.get("seccion_nombre", "")
    tipo = e["tipo"]
    if tipo == "seccion":
        return f"Vigilando {seccion}", f"{e['cantidad']} productos\nDesde {clp(e['precio'])}"
    if tipo == "nueva":
        return f"Nuevo · {seccion}", f"{nombre}\n{clp(e['precio'])}"
    if tipo == "vuelve":
        return f"Volvió el stock · {seccion}", f"{nombre}\n{clp(e['precio'])}"
    if tipo == "sin_stock":
        return f"Sin stock · {seccion}", f"{nombre}\nÚltimo precio: {clp(e['precio'])}"
    dif = e["precio"] - e["anterior"]
    pct = dif / e["anterior"] * 100
    flecha = "Bajó" if dif < 0 else "Subió"
    return (f"{flecha} {clp(abs(dif))} ({pct:+.1f}%)",
            f"{nombre}\n{clp(e['anterior'])} → {clp(e['precio'])}")


def registrar_historial(eventos):
    nuevo = not HISTORIAL_FILE.exists()
    with HISTORIAL_FILE.open("a", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f, delimiter=";")
        if nuevo:
            w.writerow(HISTORIAL_COLUMNAS)
        ahora = datetime.now().strftime("%Y-%m-%d %H:%M")
        for e in eventos:
            w.writerow([ahora, e["tipo"], e["id"], e["nombre"], e.get("anterior", ""), e["precio"],
                        e.get("cantidad", ""), e["url"], e["seccion"], e["seccion_nombre"]])


def leer_historial(limite=400):
    if not HISTORIAL_FILE.exists():
        return []
    with HISTORIAL_FILE.open(encoding="utf-8-sig", newline="") as f:
        filas = list(csv.DictReader(f, delimiter=";"))
    return filas[-limite:][::-1]


# ---------------------------------------------------------------- Notificaciones

PS_APP_ID = r"{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe"

PS_TOAST = r"""
$ErrorActionPreference = 'Stop'
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null
$xmlText = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('__XML__'))
$xml = New-Object Windows.Data.Xml.Dom.XmlDocument
$xml.LoadXml($xmlText)
$toast = New-Object Windows.UI.Notifications.ToastNotification $xml
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('__APPID__').Show($toast)
"""


def notificar(titulo, cuerpo, url=None):
    lineas = "".join(f"<text>{escape(l)}</text>" for l in [titulo, *cuerpo.split("\n")][:3])
    attr_url = escape(url or "https://www.solotodo.cl/", {'"': "&quot;"})
    xml = (
        f'<toast launch="{attr_url}" activationType="protocol">'
        f'<visual><binding template="ToastGeneric">{lineas}</binding></visual>'
        f'<actions><action content="Ver en SoloTodo" activationType="protocol" arguments="{attr_url}"/></actions>'
        f"</toast>"
    )
    script = PS_TOAST.replace("__XML__", base64.b64encode(xml.encode("utf-8")).decode()).replace("__APPID__", PS_APP_ID)
    r = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", "-"],
        input=script, text=True, capture_output=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if r.returncode != 0:
        log.error("No se pudo mostrar la notificación: %s", r.stderr.strip())


ETIQUETAS = {"seccion": "secciones nuevas", "baja": "bajaron", "sube": "subieron", "nueva": "nuevos",
             "vuelve": "volvieron", "sin_stock": "sin stock"}


def enviar_alertas(eventos):
    # Un producto puede estar en varias secciones: se avisa una sola vez
    unicos, vistos = [], set()
    for e in eventos:
        clave = (e["tipo"], e["id"] or e["seccion"])
        if clave not in vistos:
            vistos.add(clave)
            unicos.append(e)
    if len(unicos) <= MAX_TOASTS:
        for e in unicos:
            notificar(*texto_evento(e), url=e["url"])
        return
    partes = [f"{sum(e['tipo'] == t for e in unicos)} {txt}" for t, txt in ETIQUETAS.items()
              if any(e["tipo"] == t for e in unicos)]
    mejor = min(unicos, key=lambda e: e["precio"])
    notificar(f"{len(unicos)} cambios en SoloTodo", ", ".join(partes) +
              f"\nMás barato: {nombre_corto(mejor['nombre'])} {clp(mejor['precio'])}")


# ---------------------------------------------------------------- Ciclo principal

ORDEN = {"seccion": 0, "baja": 1, "nueva": 2, "vuelve": 3, "sube": 4, "sin_stock": 5}


def cargar_estado():
    estado = cargar_json(ESTADO_FILE, None) or {}
    estado.setdefault("secciones", {})
    return estado


def revisar(cfg=None):
    """Consulta SoloTodo, compara con lo guardado, notifica y devuelve la lista de eventos."""
    cfg = cfg or cargar_config()
    if not cfg["secciones"]:
        log.info("No hay secciones vigiladas.")
        return []
    with bloqueo():
        estado = cargar_estado()
        anteriores = estado["secciones"]
        nuevas, eventos, avisar = {}, [], []
        for s in cfg["secciones"]:
            previo = anteriores.get(s["id"])
            try:
                res = buscar(s["categoria"], s["filtros"])
            except Exception as e:
                log.warning("No se pudo revisar «%s»: %s", s["nombre"], e)
                if previo:
                    nuevas[s["id"]] = previo
                continue
            if not res["completo"]:
                log.warning("«%s» tiene demasiados productos (%d); se revisan solo los más baratos.",
                            s["nombre"], res["cantidad"])
            ahora = res["productos"]
            info = {"seccion": s["id"], "seccion_nombre": s["nombre"]}
            if previo is None:
                evs = []
                if ahora:
                    barato = min(ahora.values(), key=lambda p: p["precio"])
                    evs = [{"tipo": "seccion", "id": "", "nombre": s["nombre"], "cantidad": len(ahora),
                            "precio": barato["precio"], "url": barato["url"], **info}]
                vistos = list(ahora)
            else:
                evs = [{**e, **info} for e in comparar(previo["productos"], ahora, cfg, set(previo["vistos"]))]
                vistos = previo["vistos"] + [pid for pid in ahora if pid not in previo["vistos"]]
            nuevas[s["id"]] = {"productos": ahora, "vistos": vistos, "cantidad": res["cantidad"]}
            eventos += evs
            avisar += [e for e in evs if AVISO_DE[e["tipo"]] is None or s.get(AVISO_DE[e["tipo"]], True)]

        eventos.sort(key=lambda e: (ORDEN[e["tipo"]], e["precio"]))
        avisar.sort(key=lambda e: (ORDEN[e["tipo"]], e["precio"]))
        for e in eventos:
            titulo, cuerpo = texto_evento(e)
            log.info("%s | %s", titulo, cuerpo.replace("\n", " | "))
        if eventos:
            registrar_historial(eventos)
            if avisar:
                enviar_alertas(avisar)
        else:
            total = sum(len(v["productos"]) for v in nuevas.values())
            log.info("Sin cambios (%d secciones, %d productos).", len(nuevas), total)

        guardar_json(ESTADO_FILE, {"actualizado": datetime.now().isoformat(timespec="seconds"), "secciones": nuevas})
        return eventos


def main():
    ap = argparse.ArgumentParser(description="Alertas de precios de SoloTodo")
    ap.add_argument("--loop", action="store_true", help="revisar continuamente cada intervalo_minutos")
    ap.add_argument("--lista", action="store_true", help="mostrar productos y precios actuales")
    ap.add_argument("--test", action="store_true", help="enviar una notificación de prueba")
    args = ap.parse_args()

    configurar_log()
    cfg = cargar_config()

    if args.test:
        notificar("PriceTec: prueba", "Si ves esto, las alertas funcionan.\nClic para abrir SoloTodo")
        return
    if args.lista:
        for s in cfg["secciones"]:
            res = buscar(s["categoria"], s["filtros"])
            print(f"\n== {s['nombre']} ({res['cantidad']} productos)")
            for p in sorted(res["productos"].values(), key=lambda p: p["precio"]):
                print(f"{clp(p['precio']):>12}  {nombre_corto(p['nombre'])}")
        return
    if not args.loop:
        try:
            revisar(cfg)
        except Exception:
            log.exception("Error al revisar")
            sys.exit(1)
        return

    log.info("Modo continuo: revisando cada %d minutos (Ctrl+C para salir).", cfg["intervalo_minutos"])
    while True:
        try:
            revisar(cargar_config())
        except Exception:
            log.exception("Error al revisar; se reintentará en el próximo ciclo")
        time.sleep(cargar_config()["intervalo_minutos"] * 60)


if __name__ == "__main__":
    main()
