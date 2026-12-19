# Escáner de segmentos desconectados

Busca en el mapa de Waze de México los segmentos por los que se maneja y que no tocan a
ningún otro segmento en ninguno de sus dos extremos. Lo que encuentra se ve en el
[panel velezss](https://velezsan.github.io/panel-velezss-waze/desconectados.html).

Vive aparte del escáner del panel a propósito: otro repositorio, otro horario y otros
datos, para que nada de lo que pase aquí afecte lo demás.

## Cómo funciona

- Corre solo en GitHub Actions (`.github/workflows/escaneo.yml`): cada corrida dura unos
  100 minutos y al terminar lanza la siguiente. Cada 2 horas hay un arranque de respaldo.
- Lee el mapa sin sesión, con el modo práctica del editor, una celda a la vez y con 8
  segundos entre peticiones. Si Waze contesta 401, 403 o 429, se detiene y no insiste.
- Usa la misma malla del panel (celdas de 0.06°). Empieza por las celdas donde el panel
  ya vio calles y deja para después las vacías. Una vuelta completa tarda de 4 a 5 días.
- En la franja de la frontera norte pregunta a los dos servidores (ROW y NA) y se queda
  con el que tenga más segmentos en esa celda.

## Qué cuenta como desconectado

Cada nodo de Waze trae la lista completa de los segmentos que llegan a él. Si en los dos
nodos de un segmento esa lista es él mismo y nadie más, está suelto. No se cuentan los
senderos, andadores, escaleras, vías de tren ni pistas, que van sueltos a propósito.

## Archivos

- `escaner/escanear.py`: el escáner.
- `escaner/mx_estados.geojson`: el contorno de los estados (copia del que usa el panel).
- `datos/desconectados.json`: lo que lee el panel.
- `estado/orden.json.gz`: qué celdas se recorren y en qué orden (se calcula una sola vez).
- `estado/avance.json`: por dónde va la vuelta y lo encontrado en cada celda.

Para apagarlo: pestaña Actions → «Escaneo de segmentos desconectados» → Disable workflow.
