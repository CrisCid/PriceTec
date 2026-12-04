# Doble clic para abrir la interfaz de PriceTec en el navegador (sin ventana de consola).
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import interfaz

interfaz.main()
