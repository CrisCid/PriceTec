# PriceTec

Vigila búsquedas de [SoloTodo](https://www.solotodo.cl) y avisa con notificaciones de Windows cuando:

- **cambia el precio** de un producto de la sección,
- **aparece un producto nuevo** (o vuelve a tener stock),
- **un producto se queda sin stock** (sale de la lista).

Una *sección* es cualquier búsqueda filtrada de cualquier categoría de SoloTodo, por ejemplo
"Tarjetas de video · RTX 5080", "Monitores · 27\" · 144 Hz o más · Curvatura" o
"Equipos de audio · Soundbar · Dolby Atmos".

## Funciones

- **Explorar**: todas las categorías de SoloTodo con sus filtros, resultados agrupados por modelo, marca, tamaño, etc.
  También se puede pegar un enlace de solotodo.cl para abrir esa misma búsqueda.
- **Historial de la sección**: precio más bajo, promedio y más alto de toda la sección día a día (30 días a 1 año),
  e historial por producto con precios por tienda.
- **Filtros propios** que SoloTodo no tiene, detectados en las descripciones de las tiendas
  (por ahora: Dolby Atmos en equipos de audio).
- **Actividad**: registro de todos los cambios detectados.
- Revisión automática cada N minutos con el Programador de tareas de Windows, también al iniciar sesión.

## Requisitos

- Windows 10/11
- Python 3.10 o superior (no usa paquetes externos)

## Uso

**`PriceTec.exe`** abre la interfaz y deja un ícono en la bandeja de Windows (junto al reloj) que la
mantiene siempre encendida. Si el servidor se cae, la bandeja lo vuelve a iniciar. Desde el ícono:

- **clic**: abre PriceTec en el navegador;
- **clic derecho**: *Revisar precios ahora*, *Iniciar con Windows* (activar o desactivar) y *Salir*.

```powershell
.\PriceTec.exe --activar-inicio   # iniciar en la bandeja al iniciar sesión en Windows
.\PriceTec.exe --quitar-inicio    # dejar de iniciarlo con Windows
.\compilar_exe.ps1                # volver a compilar PriceTec.exe desde lanzador\PriceTec.cs
```

El ejecutable usa el compilador de C# que ya trae Windows y no requiere instalar nada. Debe quedar
en la misma carpeta que `interfaz.py`.

```powershell
# Sin el ejecutable: abrir la interfaz en el navegador (o doble clic en PriceTec.pyw)
python interfaz.py

# Registrar la revisión automática (cada 30 minutos y al iniciar sesión)
.\instalar_tarea.ps1

# Quitar la revisión automática
.\instalar_tarea.ps1 -Quitar
```

Otros comandos:

```powershell
python pricetec.py          # revisa una vez
python pricetec.py --lista  # muestra productos y precios de cada sección
python pricetec.py --test   # envía una notificación de prueba
```

La interfaz corre solo en `http://127.0.0.1` (puertos 8791–8799). Abierta con `PriceTec.exe` queda
siempre encendida; abierta con `python interfaz.py` se cierra sola cuando no hay ninguna pestaña
abierta. Las alertas no dependen de ella: las hace la tarea programada.

## Archivos

| Archivo | Qué es |
|---|---|
| `pricetec.py` | Núcleo: búsquedas en SoloTodo, comparación, notificaciones, revisión |
| `historia.py` | Historial de precios por sección y por producto |
| `interfaz.py` / `interfaz.html` | Servidor local y la interfaz web |
| `instalar_tarea.ps1` | Registra la tarea en el Programador de tareas |
| `PriceTec.exe` | Ícono en la bandeja que mantiene la interfaz encendida (fuente en `lanzador/PriceTec.cs`) |
| `compilar_exe.ps1` | Compila `PriceTec.exe` |
| `PriceTec.pyw` | Abre la interfaz sin ventana de consola (alternativa sin el ejecutable) |

Los datos de cada usuario (`config.json`, `estado.json`, `historial.csv`, cachés y log) se crean
al usarlo y no se suben al repositorio.

Los datos vienen de la API pública de SoloTodo; PriceTec no está afiliado a SoloTodo.
