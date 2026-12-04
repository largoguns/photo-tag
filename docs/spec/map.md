# Mapa

Las fotos escaneadas no traen coordenadas, así que el mapa muestra las **ubicaciones** ([pantallas](screens.md)) que un administrador ha situado, no fotos sueltas.

- **Situar una ubicación** (Administración → Ubicaciones → ficha, sección «En el mapa»; en escritorio, a la derecha de los formularios; en móvil, la primera):
  - **Búsqueda en OpenStreetMap (Nominatim):**
    - parte del nombre y la localidad («Piso Los Tarantos, Sevilla»);
    - por la política de uso de Nominatim, solo se busca al pulsar «Buscar», nunca mientras se escribe, y como mucho una vez por segundo;
    - elegir un resultado coloca el punto y rellena la localidad (ciudad, pueblo o municipio) si estaba vacía.
  - **A mano:** tocar el mapa pone el punto, y se puede arrastrar.
  - **«Guardar en el mapa»** guarda la posición y la localidad; «Quitar del mapa» las borra. Si el punto se mueve y aún no se ha guardado, la sección lo avisa y resalta ese botón. Cada formulario de la ficha dice qué guarda («Guardar nombre», «Guardar en el mapa»).
  - Las coordenadas se escriben en la página sin formato local: con coma decimal, el navegador leería 37,38 como 37.
  - Queda en la auditoría (`location.place`, `location.unplace`).
  - No se reexporta nada, porque el XMP solo lleva el nombre de la ubicación.
- **Al revisar un lugar nuevo**, la localidad propuesta se puede corregir junto al nombre, y hay un enlace «Situar en el mapa».
- **En la lista de Ubicaciones**, cada fila muestra la localidad y la insignia «Sin situar». Un filtro «Sin situar en el mapa (N)» las reúne, y la portada de Administración da el número.
- **Al fusionar**, el destino conserva su posición y su localidad, o hereda las de la absorbida si no tenía.
- **Pantalla «Mapa»** (`/map/`, quinto destino de la navegación):
  - **Marcadores:** uno por ubicación situada que tenga fotos visibles, con la miniatura de una de sus fotos y una insignia con su número.
  - **Agrupación:** con el zoom alejado, los marcadores se agrupan en círculos con la **suma de fotos** (Leaflet.markercluster), y al acercarse se separan.
  - **Encuadre:** el mapa se abre ajustado a todos los puntos.
  - **Detalle:** tocar un marcador abre una hoja inferior en móvil, o un panel lateral en escritorio, con el nombre, la localidad, hasta 6 miniaturas que abren cada foto y «Ver en la galería (N fotos)», que lleva a la galería filtrada por esa ubicación.
  - **Sin datos:** se explica que todavía no hay ubicaciones situadas; los administradores ven un enlace para situarlas y cuántas faltan.
- **Implementación:**
  - Leaflet 1.9.4 y Leaflet.markercluster 1.5.3 se guardan en `static/vendor/leaflet/`, con sus licencias y sin CDN, y solo se cargan en esas dos pantallas (`static/js/map.js`);
  - los datos los prepara `catalog/services/geo.py` y van incrustados en la página;
  - las miniaturas son las vistas protegidas de siempre;
  - el lienzo del mapa tiene sus propios gestos (arrastre y pellizco), aunque el zoom de la página sigue bloqueado.

## Antes y ahora

Los lugares con alguna foto de hoy ([antes y ahora](then-and-now.md)) llevan una marca en el mapa; el interruptor «Antes y ahora» muestra solo esos y su panel enlaza al comparador. Si un lugar no está situado y una foto de hoy de una de sus fotos trae GPS, los administradores pueden situarlo con esa posición desde el comparador.
