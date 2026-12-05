"""Interfaz de PriceTec: un pequeño servidor local que se abre en el navegador.

    python interfaz.py              (o doble clic en PriceTec.pyw)
    python interfaz.py --siempre    no se cierra nunca (lo usa PriceTec.exe, el ícono de la bandeja)
    python interfaz.py --no-abrir   no abre el navegador

Sin --siempre se cierra sola unos minutos después de cerrar la pestaña del navegador.
"""

import json
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import historia
import pricetec as pt

PUERTOS = range(8791, 8800)  # usa el primero libre
HTML_FILE = pt.BASE / "interfaz.html"
CIERRE_SIN_USO = 180  # segundos sin señal del navegador antes de cerrarse
VIGENCIA_BUSQUEDA = 600
PAGINAS_EXPLORAR = 5  # hasta 1.000 productos al explorar; las secciones vigiladas se revisan completas
RESERVADOS = {"cat", "agrupar", "todo", "forzar", "dias"}
PROFESIONAL = re.compile(r"\b(pro|quadro|firepro|ada|blackwell)\b", re.I)
HOSTS_VALIDOS = set()

ultimo_ping = time.time()
servidor_activo = None
_cache = {}
_lock_cache = threading.Lock()


# ---------------------------------------------------------------- Búsquedas con caché

def busqueda(cat, filtros, todo=False, con_specs=False, forzar=False):
    clave = (int(cat), pt.query_filtros(filtros))
    with _lock_cache:
        c = _cache.get(clave)
    valido = (c and not forzar and time.time() - c["t"] < VIGENCIA_BUSQUEDA
              and (c["res"]["completo"] or not todo) and ("specs" in c["res"] or not con_specs))
    if valido:
        return c["res"]
    res = pt.buscar(cat, filtros, max_paginas=25 if todo else PAGINAS_EXPLORAR, con_specs=con_specs)
    with _lock_cache:
        _cache[clave] = {"t": time.time(), "res": res}
    return res


def leer_filtros(q):
    return pt.normalizar_filtros({k: v for k, v in q.items() if k not in RESERVADOS})


def campo_de_filtro(filtro, specs):
    """Busca qué especificación de los productos corresponde a un filtro (ej. "gpus" -> "gpu_id")."""
    ids = {o["id"] for o in filtro["opciones"]}
    if not ids or not specs:
        return None
    conteo = Counter(k for sp in specs.values() for k, v in sp.items() if k.endswith("_id") and str(v) in ids)
    if not conteo:
        return None
    campo, n = conteo.most_common(1)[0]
    return campo if n >= 0.8 * len(specs) else None


# ---------------------------------------------------------------- API de lectura

def api_categorias(q):
    return [{"id": c["id"], "nombre": c["nombre"], "slug": c["slug"]} for c in pt.categorias()]


def api_filtros(q):
    return pt.filtros_categoria(int(q["cat"]))


def api_buscar(q):
    cat = int(q["cat"])
    filtros = leer_filtros(q)
    agrupar = q.get("agrupar", "")
    res = busqueda(cat, filtros, todo=q.get("todo") == "1", con_specs=bool(agrupar), forzar=q.get("forzar") == "1")
    productos = sorted(({**p, "id": pid, "nombre_corto": pt.nombre_corto(p["nombre"])}
                        for pid, p in res["productos"].items()), key=lambda p: p["precio"])
    aggs = {k: {str(a["id"]): a["doc_count"] for a in v} for k, v in res["aggs"].items() if isinstance(v, list)}

    grupos = None
    if agrupar:
        definicion = next((f for g in pt.filtros_categoria(cat) for f in g["filtros"] if f["nombre"] == agrupar), None)
        if definicion:
            campo = campo_de_filtro(definicion, res.get("specs", {}))
            precios = {}
            if campo:
                for pid, sp in res["specs"].items():
                    if pid in res["productos"]:
                        precios.setdefault(str(sp.get(campo)), []).append(res["productos"][pid]["precio"])
            conteo = aggs.get(agrupar, {})
            grupos = []
            for orden, o in enumerate(definicion["opciones"]):
                n = conteo.get(o["id"]) or len(precios.get(o["id"], []))
                if not n:
                    continue
                ps = precios.get(o["id"], [])
                grupos.append({"id": o["id"], "nombre": o["nombre"], "cantidad": n, "orden": orden,
                               "desde": min(ps) if ps else None, "hasta": max(ps) if ps else None})
            if definicion["titulo"].lower().startswith("modelo") and campo:
                # Modelos: más caros primero; las líneas profesionales (Quadro, RTX PRO, Radeon Pro…) al final
                grupos.sort(key=lambda g: (bool(PROFESIONAL.search(g["nombre"])), -(g["desde"] or 0)))
            elif definicion["tipo"] == "exact":
                grupos.sort(key=lambda g: -g["cantidad"])  # marcas, tipos, etc.: los más comunes primero

    sid = pt.id_seccion(cat, filtros)
    vigilada = next((s for s in pt.cargar_config()["secciones"] if s["id"] == sid), None)
    return {
        "categoria": {k: v for k, v in pt.categoria(cat).items() if k != "plantilla"},
        "filtros": filtros,
        "id": sid,
        "nombre": vigilada["nombre"] if vigilada else pt.nombre_seccion(cat, filtros),
        # SoloTodo cuenta también productos sin precio en pesos; si la lista está completa se usa su largo
        "cantidad": len(productos) if res["completo"] else res["cantidad"],
        "completo": res["completo"],
        "productos": productos,
        "aggs": aggs,
        "grupos": grupos,
    }


def api_historial(q):
    cat = int(q["cat"])
    filtros = leer_filtros(q)
    dias = max(7, min(365, int(q.get("dias", 365))))
    res = busqueda(cat, filtros, todo=True)
    estado = pt.cargar_estado()
    extra = estado["secciones"].get(pt.id_seccion(cat, filtros), {}).get("vistos", [])
    return historia.historial_seccion(res["productos"], extra, dias, forzar=q.get("forzar") == "1")


def api_datos(q):
    cfg = pt.cargar_config()
    estado = pt.cargar_estado()
    resumen = {}
    for s in cfg["secciones"]:
        s["categoria_nombre"] = pt.categoria(s["categoria"])["nombre"]
        prods = estado["secciones"].get(s["id"], {}).get("productos", {})
        if prods:
            pid, barato = min(prods.items(), key=lambda kv: kv[1]["precio"])
            resumen[s["id"]] = {"cantidad": len(prods), "min": barato["precio"],
                                "min_nombre": pt.nombre_corto(barato["nombre"]), "imagen": barato.get("imagen", "")}
        else:
            resumen[s["id"]] = {"cantidad": 0}
    return {"config": cfg, "resumen": resumen, "actualizado": estado.get("actualizado"), "eventos": pt.leer_historial()}


def powershell(args):
    return subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", *args],
        capture_output=True, text=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def api_tarea(q):
    r = powershell(["-Command",
        "$t = Get-ScheduledTask -TaskName 'PriceTec - alertas SoloTodo' -ErrorAction SilentlyContinue;"
        "if (-not $t) { '{}' } else { $i = $t | Get-ScheduledTaskInfo;"
        "@{ estado = [string]$t.State; ultima = $i.LastRunTime.ToString('s'); proxima = $i.NextRunTime.ToString('s');"
        "resultado = $i.LastTaskResult } | ConvertTo-Json -Compress }"])
    try:
        return json.loads(r.stdout.strip() or "{}")
    except json.JSONDecodeError:
        return {}


# ---------------------------------------------------------------- Acciones

def resumen_eventos(eventos):
    return [{"tipo": e["tipo"], "titulo": pt.texto_evento(e)[0], "nombre": pt.nombre_corto(e["nombre"])}
            for e in eventos]


def api_secciones(body):
    cfg = pt.cargar_config()
    accion = body.get("accion")

    if accion == "agregar":
        cat = int(body["categoria"])
        filtros = pt.normalizar_filtros(body.get("filtros"))
        sid = pt.id_seccion(cat, filtros)
        if any(s["id"] == sid for s in cfg["secciones"]):
            return {"ok": True, "id": sid, "eventos": []}
        if not busqueda(cat, filtros)["cantidad"]:
            raise ValueError("Esa búsqueda no tiene productos en SoloTodo ahora.")
        nombre = (body.get("nombre") or "").strip() or None
        cfg["secciones"].append(pt.nueva_seccion(cat, filtros, nombre))
        pt.guardar_config(cfg)
        return {"ok": True, "id": sid, "eventos": resumen_eventos(pt.revisar(cfg))}

    s = next((x for x in cfg["secciones"] if x["id"] == body.get("id")), None)
    if not s:
        raise ValueError("Esa sección no está vigilada.")
    if accion == "quitar":
        cfg["secciones"].remove(s)
    elif accion == "avisos":
        for a in pt.AVISOS:
            if a in body.get("avisos", {}):
                s[a] = bool(body["avisos"][a])
    elif accion == "renombrar":
        nombre = (body.get("nombre") or "").strip()
        if not nombre:
            raise ValueError("El nombre no puede quedar vacío.")
        s["nombre"] = nombre[:80]
    else:
        raise ValueError("Acción desconocida.")
    pt.guardar_config(cfg)
    return {"ok": True, "eventos": []}


def api_ajustes(body):
    cfg = pt.cargar_config()
    mensajes = []
    if "cambio_minimo_clp" in body:
        cfg["cambio_minimo_clp"] = max(1, int(body["cambio_minimo_clp"]))
    cambio_intervalo = False
    if "intervalo_minutos" in body:
        nuevo = max(5, int(body["intervalo_minutos"]))
        cambio_intervalo = nuevo != cfg["intervalo_minutos"]
        cfg["intervalo_minutos"] = nuevo
    pt.guardar_config(cfg)
    if cambio_intervalo:
        r = powershell(["-File", str(pt.BASE / "instalar_tarea.ps1")])
        if r.returncode == 0:
            mensajes.append(f"Tarea programada actualizada: cada {cfg['intervalo_minutos']} minutos.")
        else:
            mensajes.append("No se pudo actualizar la tarea programada: " + (r.stderr or r.stdout).strip()[:300])
    return {"ok": True, "mensajes": mensajes}


def api_revisar(body):
    eventos = pt.revisar()
    with _lock_cache:
        _cache.clear()
    return {"ok": True, "eventos": resumen_eventos(eventos)}


def api_test(body):
    pt.notificar("PriceTec: prueba", "Si ves esto, las alertas funcionan.")
    return {"ok": True}


RUTAS_GET = {
    "/api/datos": api_datos,
    "/api/categorias": api_categorias,
    "/api/filtros": api_filtros,
    "/api/buscar": api_buscar,
    "/api/historial": api_historial,
    "/api/tarea": api_tarea,
    "/api/ping": lambda q: {"app": "pricetec"},
}
def api_salir(body):
    """Cierra el servidor (lo usa "Salir" en el ícono de la bandeja)."""
    def cerrar():
        time.sleep(0.3)
        servidor_activo.shutdown()
    threading.Thread(target=cerrar, daemon=True).start()
    return {"ok": True}


RUTAS_POST = {
    "/api/salir": api_salir,
    "/api/secciones": api_secciones,
    "/api/ajustes": api_ajustes,
    "/api/revisar": api_revisar,
    "/api/test": api_test,
}


# ---------------------------------------------------------------- Servidor

class Manejador(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _responder(self, codigo, cuerpo, tipo="application/json; charset=utf-8"):
        datos = cuerpo if isinstance(cuerpo, bytes) else json.dumps(cuerpo, ensure_ascii=False).encode("utf-8")
        self.send_response(codigo)
        self.send_header("Content-Type", tipo)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(datos)))
        self.end_headers()
        self.wfile.write(datos)

    def _host_valido(self):
        global ultimo_ping
        if self.headers.get("Host") not in HOSTS_VALIDOS:
            self._responder(403, {"error": "Host no permitido"})
            return False
        ultimo_ping = time.time()
        return True

    def do_GET(self):
        if not self._host_valido():
            return
        url = urlparse(self.path)
        if url.path in ("/", "/index.html"):
            self._responder(200, HTML_FILE.read_bytes(), "text/html; charset=utf-8")
        elif url.path in RUTAS_GET:
            # Los filtros pueden repetirse (ej. dos marcas): se guardan como listas
            q = {k: (v if len(v) > 1 else v[0]) for k, v in parse_qs(url.query).items()}
            self._ejecutar(lambda: RUTAS_GET[url.path](q))
        else:
            self._responder(404, {"error": "No encontrado"})

    def do_POST(self):
        if not self._host_valido():
            return
        # Cabecera propia: impide que otras páginas web envíen formularios a este servidor
        if self.headers.get("X-PriceTec") != "1":
            self._responder(403, {"error": "Solicitud no permitida"})
            return
        ruta = urlparse(self.path).path
        if ruta not in RUTAS_POST:
            self._responder(404, {"error": "No encontrado"})
            return
        largo = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(largo) or b"{}")
        except json.JSONDecodeError:
            self._responder(400, {"error": "JSON inválido"})
            return
        self._ejecutar(lambda: RUTAS_POST[ruta](body))

    def _ejecutar(self, fn):
        try:
            self._responder(200, fn())
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            pass  # el navegador cerró o recargó la página antes de recibir la respuesta
        except (ValueError, RuntimeError, KeyError) as e:
            self._responder(400, {"error": str(e)})
        except Exception as e:
            pt.log.exception("Error en la interfaz")
            self._responder(500, {"error": f"{type(e).__name__}: {e}"})


class Servidor(ThreadingHTTPServer):
    # En Windows, SO_REUSEADDR permitiría compartir un puerto ya usado por otro programa
    allow_reuse_address = False
    daemon_threads = True

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def vigilante(servidor):
    while True:
        time.sleep(15)
        if time.time() - ultimo_ping > CIERRE_SIN_USO:
            servidor.shutdown()
            return


def es_pricetec(puerto):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{puerto}/api/ping", timeout=2) as r:
            return json.load(r).get("app") == "pricetec"
    except Exception:
        return False


def main():
    pt.configurar_log()
    abrir = "--no-abrir" not in sys.argv
    for puerto in PUERTOS:
        url = f"http://127.0.0.1:{puerto}/"
        try:
            servidor = Servidor(("127.0.0.1", puerto), Manejador)
        except OSError:
            if es_pricetec(puerto):  # ya hay una interfaz abierta: solo abre la pestaña
                if abrir:
                    webbrowser.open(url)
                return
            continue  # el puerto lo usa otro programa
        break
    else:
        pt.log.error("No hay puertos libres para la interfaz (%s-%s).", PUERTOS.start, PUERTOS.stop - 1)
        return
    global servidor_activo
    servidor_activo = servidor
    HOSTS_VALIDOS.update({f"127.0.0.1:{puerto}", f"localhost:{puerto}"})
    pt.log.info("Interfaz disponible en %s", url)
    if "--siempre" not in sys.argv:
        threading.Thread(target=vigilante, args=(servidor,), daemon=True).start()
    if abrir:
        webbrowser.open(url)
    servidor.serve_forever()


if __name__ == "__main__":
    main()
