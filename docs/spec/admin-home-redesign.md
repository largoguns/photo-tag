# Nueva portada de Administración

> Especificación de funcionalidad. Sustituye la portada de [Administración](administration.md) (`/admin/`, `templates/catalog/admin/home.html`): de una rejilla de tarjetas iguales a **bloques por área**, cada uno con su icono y su color, y una franja **«Requiere atención»** arriba. Prototipo aprobado en el lienzo «PhotoTag · Nueva Administración» (móvil y escritorio). Incluye «Limpiar personas» de [eliminar personas](delete-persons.md).

## Objetivo

La portada tiene unas 20 tarjetas sin icono, todas al mismo nivel y en el orden en que se fueron añadiendo. Los avisos (escaneos por revisar, fechas incoherentes…) están repartidos y cuesta ver qué hay pendiente.

Se quiere:

1. Ver **de un vistazo qué requiere atención**, en un solo sitio.
2. Encontrar cada opción por **área**, reconocible por su **icono y color**.
3. Una portada más **compacta**, que en el móvil se recorra con el pulgar y en el escritorio aproveche el ancho.

## Estructura

De arriba abajo:

1. Barra superior con «Administración» (como ahora).
2. **Requiere atención** (o «Todo en orden»).
3. **Bloques**: Revisión, Catálogo, Imagen e IA, Vídeos y música, Compartir y Sistema.
4. **Actividad reciente** (como ahora).

### Requiere atención

Una tarjeta con borde y fondo cálidos (tono ámbar oscuro), icono `warning` y el título «Requiere atención». Dentro, un **chip por cada aviso activo**, que enlaza a su pantalla. **En móvil (< 600 px) va plegada por defecto**, con el número de avisos junto al título, para no ocupar la pantalla; se despliega al tocarla. Desde 600 px se muestra abierta:

| Aviso | Chip | Enlace |
|---|---|---|
| Escaneos por revisar | «3 escaneos por revisar» | Cola de revisión |
| Fechas incoherentes | «2 fechas incoherentes» | Fechas incoherentes |
| Eventos sin protagonistas | «4 eventos sin protagonistas» | Eventos sin protagonistas |
| Tratamientos por separar | «2 nombres con tratamiento» | Tratamientos en el nombre |
| Tipos de evento por revisar | «1 tipo de evento por revisar» | Tipos de evento |
| Ubicaciones por revisar | «2 ubicaciones por revisar» | Ubicaciones |
| Anécdotas por decidir | «1 anécdota por decidir» | Anécdotas con avisos |
| Canciones con error | «3 canciones con error» | Música |
| Vídeos automáticos en pausa | «Vídeos en pausa: disco casi lleno» | Vídeos |
| IA de pago en pausa | «IA de pago en pausa» | IA de pago |
| Ojos por corregir | «5 versiones con ojos por corregir» | Color de ojos ([color de ojos](eye-color.md)) |
| Miniaturas pendientes | «12 fotos sin miniaturas» | (sin enlace: se generan solas) |
| Avisos del archivo (solo superadmin) | El texto del aviso, p. ej. «4 ficheros sin subir a Drive», «Copia en los discos fallida» | Archivo y copias |

- Los chips de los avisos de «hay trabajo» (revisión, catálogo) van en ámbar; los de estado del sistema (archivo, IA, vídeos), en el azul del bloque Sistema. El color sale del bloque al que pertenece el aviso.
- Cada chip, con altura táctil (≥ 36 px y zona de toque de 44 px) y texto en singular o plural según el número.
- Sin ningún aviso: una sola línea en verde, icono `check_circle` y **«Todo en orden»**.
- Los avisos de un bloque solo se muestran a quien puede ver ese bloque (los del archivo, solo a superadmin).

### Bloques

Cada bloque es una tarjeta con:

- **Cabecera**: el icono del bloque en un círculo de 48 px con el **color de acento del bloque** sobre su fondo tonal, el título y una línea de subtítulo en gris.
- **Filas**: una por opción, de 64 px de alto como mínimo, enlace a toda la fila, con:
  - a la izquierda, el icono propio de la opción en un cuadrado redondeado de 36 px (trazo en el color del bloque, fondo neutro);
  - el nombre y, debajo, el dato en gris (una línea, con puntos suspensivos si no cabe);
  - a la derecha, la insignia del aviso si lo hay (ámbar para pendientes, azul para información) y una flecha `chevron_right`.
- Separadores finos entre filas.
- Una fila sin permiso no se muestra; un bloque sin filas visibles tampoco.

| Bloque | Icono | Acento (claro / fondo tonal) | Subtítulo | Filas |
|---|---|---|---|---|
| **Revisión** | `fact_check` | `#ffb77c` / `#4a2c10` | «Lo que entra y lo que no encaja» | Escanear (`scanner`, si hay escáner), Cola de revisión (`inbox`), Fechas incoherentes (`event_busy`), Eventos sin protagonistas (`person_search`), Tratamientos en el nombre (`badge`), Anécdotas con avisos (`report`) |
| **Catálogo** | `category` | `#83d5c6` / `#0e4740` | «Las piezas con las que se cataloga» | Tipos de evento (`label`), Ubicaciones (`location_on`), Fusionar personas (`merge`), Limpiar personas (`person_remove`), Umbrales de votación (`tune`) |
| **Imagen e IA** | `wand_stars` | `#d0bcff` / `#3e2a73` | «Restaurar, colorear y versiones» | Coloreado y restauración (`palette`), IA de pago (`star_shine`, si está configurada), Color de ojos (`visibility`), Recuperar bordes (`rounded_corner`, solo con propuestas; [esquinas redondeadas](rounded-corners.md)), Miniaturas (`image`) |
| **Vídeos y música** | `movie` | `#ffb0c8` / `#5a1d36` | «Recuerdos en movimiento» | Vídeos (`movie`), Música (`music_note`) |
| **Compartir** | `share` | `#a9d78f` / `#25461a` | «Fuera de PhotoTag» | Webs para la familia (`public`) |
| **Sistema** | `admin_panel_settings` | `#adc6ff` / `#173a7a` | «Copias, usuarios, auditoría y uso» (superadmin) · «Cómo se usa PhotoTag» (administradores) | Archivo y copias (`cloud_sync`), «Uso de funcionalidades» (`monitoring`; dato: «N candidatas a retirar», [uso de funcionalidades](feature-usage.md)), Usuarios (`manage_accounts`), Auditoría (`history`). Un administrador no superadmin solo ve «Uso de funcionalidades» |

Datos de cada fila (lo que hoy muestra cada tarjeta, en una línea):

- **Escanear**: «Escáner de red: coloca las fotos y pulsa».
- **Cola de revisión**: «Escaneos con recortes por confirmar»; insignia «N pendientes».
- **Fechas incoherentes**: «Fechas que no encajan con quién sale»; insignia «N fotos».
- **Eventos sin protagonistas**: «“Cumpleaños de María” → María»; insignia «N por enlazar».
- **Tratamientos en el nombre**: «“Abuela Ana” → tratamiento + nombre»; insignia «N por separar».
- **Anécdotas con avisos**: «Protagonistas discutidos»; insignia «N por decidir». La fila se muestra siempre (hoy solo aparece con avisos).
- **Tipos de evento**: «Catálogo editable»; insignia «N por revisar».
- **Ubicaciones**: «Renombrar, fusionar y situar en el mapa»; insignias «N por revisar» (ámbar) y «N sin situar» (azul).
- **Fusionar personas**: «Unificar duplicados».
- **Limpiar personas**: «Con 1 o 2 fotos y sin relaciones · papelera»; insignia azul «N candidatas».
- **Umbrales de votación**: «N votos · N %».
- **Coloreado y restauración**: «N versiones · tamaño»; insignia azul «N lotes en curso».
- **IA de pago**: «gastado de presupuesto este mes»; insignia «En pausa».
- **Color de ojos**: «N versiones por corregir» o «Todo al día»; con versiones por corregir, el chip de «Requiere atención».
- **Miniaturas**: «Todas generadas» o «N fotos sin miniaturas: se están generando» (sin enlace; la fila no es un enlace y no lleva flecha).
- **Vídeos**: «Cola, vídeos automáticos y espacio»; insignia «En pausa».
- **Música**: «N canciones etiquetadas»; insignia «N con error».
- **Webs para la familia**: «Fotos y árbol de otra rama».
- **Archivo y copias**: resumen del estado («Drive al día · copia en los discos: hoy 04:00», o el primer aviso activo); insignia con el número de avisos.
- **Usuarios**: «Altas, roles y contraseñas».
- **Auditoría**: «Todo lo que ha hecho cada usuario».

### Archivo y copias, en su propia pantalla

Hoy la tarjeta «Archivo y copias» (`exporter/_backup_card.html`) vive dentro de la portada, con todos sus datos y botones. Pasa a **su propia pantalla** (`/admin/archive/`, solo superadmin), con el mismo contenido y los mismos botones («Comprobar conexión», «Hacer copia ahora», «Copiar a los discos ahora», «Probar restauración») y su refresco por HTMX. En la portada queda solo su fila del bloque Sistema y, si hay avisos, sus chips arriba. La vista `backup_card` se reutiliza dentro de la pantalla nueva.

### Actividad reciente

Como ahora, al final, con el mismo estilo de tarjeta que los bloques (lista dentro de una tarjeta con separadores) y el enlace «Ver toda la auditoría» (superadmin).

## Diseño

- **Móvil (390 px)**: todo en una columna; bloques uno debajo de otro con 16 px de separación; márgenes laterales de 16 px.
- **Escritorio**: contenedor de 1280 px como máximo; «Requiere atención» a todo el ancho; bloques en una rejilla `repeat(auto-fill, minmax(360px, 1fr))` con 20 px de separación y `align-items: start` (tres columnas a 1440 px, dos en pantallas medianas); actividad reciente a todo el ancho.
- **Colores**: los de cada bloque como variables CSS (`--admin-review`, `--admin-review-bg`, `--admin-catalog`… en `static/css/app.css`), con contraste comprobado (texto e iconos ≥ 4,5:1 sobre su fondo; las insignias ámbar `#ffcf9e` sobre `#4d2d0b` y azules `#d8e2ff` sobre `#1f3a6e`). Superficies y textos con los tokens M3 que ya existen.
- **Iconos**: del sprite de Material Symbols (`static/img/icons.svg`, se amplía con `scripts/agents/add_icons.py`). Añadir los que faltan: `fact_check`, `category`, `inbox`, `person_search`, `report`, `person_remove`, `star_shine`, `music_note`, `public`. Las filas y cabeceras usan `{% icon %}` (decorativos, `aria-hidden`).
- **Estados**: fila con `:hover` y `:focus-visible` (fondo un tono más claro y anillo de foco); toda la fila es el enlace.
- **Accesibilidad**: cada bloque es un `<section>` con su `<h2>`; las filas, una `<ul>` de enlaces; la insignia forma parte del nombre accesible del enlace («Cola de revisión, 3 pendientes»).
- Se quitan las clases `admin-grid`/`admin-card` de la portada (siguen donde se usen en otras pantallas, como Webs para la familia).

## Implementación

- La vista `admin_home` construye una lista de bloques y una lista de avisos con una estructura común (`catalog/services/admin_home.py`): cada fila con nombre, icono, dato, insignias, URL y permiso; cada aviso con texto, URL y bloque. La plantilla solo recorre esas listas.
- **Rendimiento**: los mismos recuentos que hoy, sin consultas por fila adicionales; como máximo 20 consultas en la portada. Los recuentos caros que ya se calculan aparte (miniaturas, archivo) se leen de su estado guardado.
- Los textos con número usan `blocktranslate count` como ahora, con su traducción al inglés en `locale/en/LC_MESSAGES/django.po`.

## Tests

- Con avisos: la franja muestra un chip por aviso con su enlace; sin avisos: «Todo en orden».
- Un administrador no superadmin ve el bloque Sistema solo con «Uso de funcionalidades», y nunca los chips del archivo.
- «Escanear» solo con escáner configurado; «IA de pago» solo si está configurada.
- Cada fila enlaza a su pantalla y muestra su insignia cuando corresponde.
- La pantalla `/admin/archive/` solo para superadmin (403 o 404 para el resto) y con sus botones funcionando como antes.
- Número de consultas de la portada acotado (`assertNumQueries` o equivalente).
- Revisión visual a 390 px y 1440 px, comparada con el prototipo.

## Criterios de aceptación

1. Al entrar en Administración, lo pendiente se ve arriba en una sola tarjeta, y con un toque se llega a cada cosa.
2. Cada área se reconoce por su icono y su color, en el móvil y en el escritorio.
3. Toda la portada cabe en una pantalla de escritorio a 1440 px sin desplazarse más allá de la actividad reciente.
4. Archivo y copias tiene su propia pantalla y la portada no carga sus detalles.

## Cambios en otros ficheros

- `administration.md`: la nueva portada (bloques y avisos) y la pantalla «Archivo y copias».
- `screens.md`: la portada de Administración.
- `drive-storage.md` y `remote-backup.md`: «Archivo y copias» pasa a ser una pantalla, no una tarjeta.
- `delete-persons.md`: la fila «Limpiar personas» en el bloque Catálogo.
