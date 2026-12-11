# Descargar, editar con IA y subir versiones hechas fuera

> Especificación de funcionalidad. Facilita **descargar** fotos y **editarlas en un chat de IA** (Gemini, ChatGPT u otro) con instrucciones preparadas, y permite guardar como **versión restaurada o coloreada** de una foto una imagen editada fuera de PhotoTag (por ejemplo, en el chat de Gemini). Reutiliza el encuadre y la alineación de [IA de Google](ai-editing-gemini.md) (`scanner/services/ai_edit/framing.py`).

## Objetivo

Para unas pocas fotos muy estropeadas, el resultado más práctico es restaurarlas o colorearlas a mano en un chat de IA (Gemini, ChatGPT…) sin pagar la API. Hoy ese resultado se queda fuera de PhotoTag.

Con esta funcionalidad, el ciclo es:

1. Sacar la foto de PhotoTag con «Editar con IA», que deja la foto y las instrucciones a un toque.
2. En el mismo chat de IA, restaurarla y, a partir de esa restauración, colorearla: dos imágenes.
3. Descargar las dos del chat y subirlas a PhotoTag, que las **alinea con el original** y las guarda como su versión restaurada y su versión coloreada.

En la vista de foto, todo sigue igual: **«Original · Restaurada · Color»**, con el mismo fundido.

## Principios

- **Solo administradores**, como el resto de versiones hechas con IA.
- **El original nunca se toca**; la catalogación, las caras, los embeddings y las sugerencias se hacen siempre sobre el original.
- **Misma geometría que el original**: la versión tiene exactamente sus dimensiones y queda alineada con él. Si no se puede alinear, no se guarda sin que el administrador lo vea y lo acepte.
- **Honestidad**: queda marcada como hecha fuera con IA.
- **Sin metadatos**: la imagen subida se recodifica sin EXIF, XMP ni GPS.
- Esta funcionalidad **no llama a ningún servicio externo**: el administrador decide dónde la edita.

## Descargar una foto

Descargar tiene que ser inmediato, sin pasar por la selección de la galería:

- En la vista de foto, botón **«Descargar»** (icono `download`) en la barra de «Ver» y en la de «Editar», visible para todos los usuarios. Con una sola versión descarga el original al momento; con más, pregunta **«¿Qué versión quieres descargar?»** con las que existan (Coloreada, Restaurada y Original, con su miniatura), la que se está viendo primera y marcada ([pantallas](screens.md), «¿Qué versión?»). Ya no hay gesto de mantener pulsado ni menú ⋮.
- JPEG de calidad 92 a resolución completa, **sin metadatos**, con un nombre neutro: `phototag-<id opaco>-original.jpg`, `…-restaurada.jpg`, `…-color.jpg` (sin nombres de personas).
- Reutiliza las vistas de descarga existentes (`restored_download`, `color_download`) y añade la del original de una foto suelta.

## Editar con IA

En «Editar», menú **«Mejorar ▾» → «Editar en una IA externa»** (solo administradores). Abre un panel guiado que deja la foto y las instrucciones listas para un chat de IA. No está atado a Gemini: arriba del panel, **«Chat de IA»** elige entre «Gemini» (por defecto, abre `https://gemini.google.com/app`), «ChatGPT» (abre `https://chatgpt.com/`) u «Otra» (no abre nada: solo copia). La elección se recuerda y es la misma que «Hecha con» al subir las versiones.

### Qué se puede y qué no

Los chats de IA no permiten abrir una conversación con una imagen ya adjunta ni con un texto ya escrito desde un enlace (`gemini.google.com/app?q=…` solo funciona con extensiones de terceros). Por eso el panel lo deja todo **en el portapapeles y a un toque**, y el chat se abre vacío:

- **Ordenador**: copiar la foto, abrir el chat, pegarla (Ctrl+V / Cmd+V) y pegar las instrucciones.

El uso previsto es **un administrador desde el ordenador**. En el móvil el panel funciona igual con «Descargar» y «Copiar instrucciones», sin atajos propios.

### El panel

Dos pasos numerados, con el botón principal de cada uno grande y el resto como acciones secundarias.

**Paso 1 · Restaurar**

- Miniatura de la foto que se enviará: el **original**. Si la foto ya tiene restaurada, se puede empezar directamente en el paso 2 con ella.
- **«Copiar foto y abrir el chat»** (ordenador): copia la imagen al portapapeles (`navigator.clipboard.write` con un `ClipboardItem` `image/png`) y abre el chat elegido en una pestaña nueva; con «Otra», el botón es «Copiar foto». Mensaje: «Foto copiada. Pégala en el chat y después pega las instrucciones».
- **«Copiar instrucciones»**, con el texto visible en un recuadro editable:

  > Restaura esta fotografía antigua. Corrige solo sus defectos: arañazos, polvo, manchas, roturas, pliegues, zonas desvaídas y falta de nitidez. No cambies nada más. Mantén exactamente el mismo encuadre, la misma proporción y el mismo tamaño que la original, sin recortar, sin girar y sin añadir bordes. No inventes ni añadas detalles, personas ni objetos, y no modifiques caras, expresiones, peinados, ropa ni posturas. Si la foto es en blanco y negro o sepia, mantenla así. Devuélveme solo la imagen restaurada.

- «Descargar», por si se prefiere adjuntarla a mano.

**Paso 2 · Colorear la restaurada** (solo si la foto es monocroma o sepia)

- Se hace **en el mismo chat**, justo después del paso 1, para que la IA parta de su propia restauración.
- **«Copiar instrucciones»**:

  > Ahora colorea la imagen restaurada que acabas de generar. Usa colores realistas y propios de la época de la foto, con tonos de piel naturales. Cambia solo el color: mantén exactamente el mismo encuadre, la misma proporción y el mismo tamaño, y no modifiques ningún detalle, cara ni forma. Devuélveme solo la imagen coloreada.

- Campo opcional **«Pista de color»** (hasta 200 caracteres: «el vestido de la novia era marfil»), que se añade al final como «Datos de color: …».

**Al final del panel**: «Cuando tengas las dos imágenes, descárgalas del chat y súbelas aquí», con el botón **«Subir versiones»**, que abre la hoja de subida de esa foto.

- Los chats de IA no garantizan el mismo tamaño en píxeles aunque se le pida; PhotoTag lo corrige al subir (ver «Procesado»).
- Las instrucciones viven en el código, versionadas, y son **las mismas** que usa la [IA de Google](ai-editing-gemini.md#instrucciones-prompts) desde PhotoTag (`scanner/services/ai_edit/prompts.py`; `catalog/services/external_prompts.py` las reutiliza). Lo editado en el recuadro solo vale para esa vez.
- Cada botón de copiar confirma con un aviso breve («Foto copiada», «Instrucciones del paso 1 copiadas») y marca el paso con ✓, para no perderse al ir y volver entre pestañas.

## Devolver la versión

### Desde la vista de foto

Botón **«Subir versiones»** (al final del panel «Editar con IA») o **«Mejorar ▾» → «Subir versiones hechas fuera»** en «Editar» (solo administradores). Hoja con **dos huecos**, cada uno con su selector de fichero (JPEG, PNG o WebP; HEIC no; hasta `EXTERNAL_VERSION_MAX_UPLOAD_MB`, 25 MB):

1. **«Restaurada»**: la imagen del paso 1.
2. **«Coloreada»**: la imagen del paso 2 (solo en fotos monocromas o sepia, o si la foto ya tiene restaurada).

Se puede rellenar uno o los dos. En el ordenador se pueden **arrastrar las dos imágenes a la vez** sobre la hoja: la que tenga color va a «Coloreada» y la otra a «Restaurada» (se puede intercambiar con un botón ⇅).

Además:

- **Hecha con**: «Gemini» (por defecto), «ChatGPT» u «Otra» (solo informativo, para el panel de la versión). Se recuerda la última elección del usuario.
- **«Solo el color»** para la coloreada (activado por defecto): se toma solo el color de la imagen subida sobre la luminancia de la **restaurada** (la que se sube a la vez o la que ya tenga la foto; si no hay, el original). Así la coloreada coincide punto por punto con la restaurada y el fundido entre las dos no tiene saltos.
- Si solo se sube, en el hueco «Restaurada», una imagen con color nuevo de una foto monocroma (la IA restauró y coloreó a la vez), se avisa y se ofrece **«Usarla para las dos»**: la restaurada se queda con su luminancia y el tono del original, y la coloreada es la imagen entera.

Al pulsar **«Subir»**, se procesa (ver abajo) y se muestra la **vista previa** de cada imagen en el comparador antes/después con el original, con:

- la calidad de la alineación en palabras («Encaja perfectamente», «Encaja bien», «Encaja con dudas»);
- **«Guardar»** y **«Descartar»**.

Nada se guarda como versión hasta pulsar «Guardar». La vista previa se borra a las 24 h si no se guarda.

## Procesado

Tarea de la cola ligera del `worker` (no espera a las pesadas), con progreso por HTMX. Pasos:

1. **Leer y limpiar**: decodificar (rechazar lo que no sea imagen o pase el límite de píxeles `EXTERNAL_VERSION_MAX_PIXELS`, 40 MP), aplicar la orientación EXIF y descartar todos los metadatos.
2. **Encajar con el original**. Las apps de IA pueden devolver la imagen a otra resolución, con otra proporción, con bordes añadidos o algo recortada. Se prueban tres encajes iniciales y se queda el de mejor correlación tras alinear:
   - **estirar**: escalar a las dimensiones del original;
   - **con bordes**: suponer que la foto se encajó centrada dentro de la imagen (como hace `framing.pad`) y recortar ese rectángulo con la proporción del original;
   - **recortada**: suponer que la imagen recortó por los lados o por arriba y abajo, y escalar para cubrir.
3. **Alinear** con `framing.align` (ECC afín sobre la luminancia). Si ECC no converge con ninguno de los tres, se intenta **ORB + RANSAC** (`cv2.estimateAffinePartial2D`) entre la luminancia de las dos imágenes y se afina con ECC.
4. **Calidad de la alineación**, por la correlación final: ≥ 0,85 «Encaja perfectamente», ≥ `EXTERNAL_VERSION_ALIGN_MIN` (0,6) «Encaja bien», por debajo «Encaja con dudas». Con dudas, la vista previa lo avisa en rojo («La IA ha cambiado el encuadre o la foto: revisa que encaja») y «Guardar» pide confirmación. Se guarda la correlación.
5. **Componer la versión** según lo elegido, con las funciones de `framing.py`:
   - Restaurada de una foto monocroma: `keep_tone(original, subida)` (la luminancia restaurada con el tono del original, para que una sepia siga siendo sepia). De una foto en color: la imagen alineada tal cual.
   - Coloreada con «Solo el color»: se alinea con la **restaurada** (la nueva o la existente; si no hay, con el original) y se compone `only_color(restaurada, subida)`. Sin la opción: la imagen alineada tal cual.
   - «Usarla para las dos»: la restaurada como `keep_tone(original, subida)` y la coloreada como la imagen alineada.
6. Guardar la vista previa (o las dos) en la caché de vistas previas, hasta «Guardar».

Al guardar una **coloreada**, como `web` no escribe imágenes, el `worker` le corrige el color de ojos de cada persona unos segundos después ([color de ojos](eye-color.md), apartado 3).

## Datos

- `PhotoVariant` con **`engine=external`**:
  - `kind=restored`: sigue habiendo **una restaurada por foto**. Guardarla sustituye a la clásica, a la de IA local o a la de Gemini, como ya pasa entre ellas (con el aviso de siempre: «Sustituirá la versión restaurada actual»).
  - `kind=colorized`: un **estilo más**, «Hecha fuera». Como mucho una por foto; guardar otra la sustituye.
  - `options`: hecha con (`gemini`, `chatgpt`, `other`), qué se subió (restaurada, coloreada, ambas), «solo el color», de qué versión partió, versión de las instrucciones y pista de color (si se usó el panel), encaje elegido, correlación, quién la subió y cuándo, tamaño de la imagen subida.
- `ExternalUpload` (vista previa pendiente de guardar): usuario, foto, fichero en la caché privada, estado, fecha de caducidad. Los ficheros viven bajo la carpeta privada de datos, se sirven solo con sesión de administrador y nunca como estáticos.
- Se audita: sacar una foto para editarla, subir, guardar y descartar, en la categoría «Fotos».

## Interfaz

### Vista de foto

- El selector sigue siendo «Original · Restaurada · Color». En color, el chip de estilo **«Hecha fuera»** convive con los demás estilos.
- Aviso discreto en estas versiones: **«Editada fuera con IA (Gemini): puede no ser exacta»** (con la herramienta elegida).
- Panel de la versión: herramienta, quién la subió y cuándo, calidad de la alineación, y «Sustituir» (abre «Subir versiones hechas fuera») y «Borrar versión».
- Botón **«Descargar»** (todos) en las barras de «Ver» y «Editar», y **«Editar en una IA externa»** y «Subir versiones hechas fuera» (administradores) en «Mejorar ▾» de «Editar».

### Galería

- Filtros «Restauradas» y «Coloreadas» con la opción **«Hechas fuera»**.
- Filtro de administradores **«Para editar fuera»**: las fotos marcadas como «Para restaurar» que aún no tienen versión restaurada, para ir trabajando la lista.

### Administración

En «Coloreado y restauración», recuento de versiones hechas fuera, por herramienta.

## Webs para la familia

En las [webs para la familia](family-sites.md), las versiones hechas fuera se incluyen como cualquier otra, con la misma nota de IA.

## Variables de entorno

| Variable | Defecto | Descripción |
|---|---|---|
| `EXTERNAL_VERSION_MAX_UPLOAD_MB` | `25` | Tamaño máximo de la imagen subida |
| `EXTERNAL_VERSION_MAX_PIXELS` | `40000000` | Píxeles máximos de la imagen subida |
| `EXTERNAL_VERSION_ALIGN_MIN` | `0.6` | Correlación por debajo de la cual se pide confirmación |

## Tests

- «Descargar» está para todos y baja la versión que se ve, sin metadatos y con nombre neutro; el menú ofrece solo las versiones que existen.
- Solo administradores ven «Editar con IA» y «Subir versiones hechas fuera», y pueden usar sus vistas.
- **Panel**: el paso 2 solo aparece en fotos monocromas o sepia; la pista se añade a las instrucciones del paso 2 y se recorta a 200 caracteres; «Copiar foto y abrir el chat» solo aparece si el navegador puede copiar imágenes (comprobando la capacidad, sin errores) y abre el chat elegido; con «Otra», solo copia. Si el navegador no puede copiar imágenes, queda «Descargar».
- **Dos huecos**: arrastrar dos imágenes las reparte por color; la coloreada con «Solo el color» se alinea con la restaurada subida a la vez y conserva su luminancia exacta.
- **Encaje** con imágenes sintéticas derivadas de una foto de prueba:
  - a otra resolución: encaja con «estirar» y queda con las dimensiones exactas;
  - con bordes añadidos hasta otra proporción: encaja con «con bordes»;
  - recortada un 5 % por los lados: encaja con «recortada»;
  - desplazada y algo girada: la alineación la corrige (diferencia pequeña con el original);
  - otra foto distinta: «Encaja con dudas», y guardar pide confirmación.
- **Componer**: restaurada de una sepia sigue siendo sepia; «Solo el color» conserva la luminancia de la restaurada; «Usarla para las dos» crea las dos versiones.
- Guardar una restaurada hecha fuera sustituye a la existente; una coloreada hecha fuera convive con los demás estilos y sustituye a la anterior hecha fuera.
- Nada se guarda como versión sin «Guardar»; las vistas previas caducan a las 24 h.
- Se rechazan ficheros que no son imagen, demasiado grandes o con demasiados píxeles, con un mensaje claro.
- La imagen guardada no lleva EXIF, XMP ni GPS.
- Nunca se calculan caras, embeddings de cara ni sugerencias a partir de una versión.
- Revisión visual de «Descargar», el panel «Editar con IA», «Subir versiones hechas fuera», y la vista previa en 1440 px (y que se puedan usar en 390 px).

## Criterios de aceptación

1. Cualquier usuario descarga con un toque la versión que está viendo de una foto.
2. En el ordenador, un administrador pulsa «Editar con IA» y «Copiar foto y abrir el chat», pega la foto y las instrucciones del paso 1 y después las del paso 2, descarga las dos imágenes, las arrastra a la vez sobre «Subir versiones» y obtiene la restaurada y la coloreada. En la vista de foto alterna entre original, restaurada y color sin saltos de encuadre.
3. Si la IA devuelve la foto con otra proporción, otro tamaño o bordes, PhotoTag la encaja sola.
4. Si se sube por error la imagen de otra foto, la vista previa avisa y no se guarda sin confirmación.
5. Las versiones hechas fuera se distinguen como tales en la vista de foto, la galería y el panel de la versión.

## Fuera de alcance

- Llamar a cualquier servicio de IA desde esta funcionalidad (para eso está [IA de Google](ai-editing-gemini.md)).
- Abrir el chat de IA con la foto adjunta o el texto escrito (no lo permiten desde un enlace).
- Extensiones de navegador propias.
- Subir versiones de varias fotos a la vez.
- Recortar o alinear a mano (si el encaje automático no vale, se descarta y se intenta de nuevo pidiendo a la IA que no cambie el encuadre).
- Colaboradores subiendo versiones.
- Atajos para el móvil: compartir con la app del chat de IA y recibir imágenes compartidas en PhotoTag (`share_target`).

## Cambios en otros ficheros

- `README.md`: fila para este fichero.
- `restore.md`, `colorize-engines.md`: el motor `external` y el estilo «Hecha fuera».
- `security.md`: las vistas previas (privadas, con sesión de administrador, caducan a las 24 h).
- `ui.md` o `screens.md`: las hojas nuevas y la entrada del menú de la foto.
