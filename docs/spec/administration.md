# Administración: cola de revisión y auditoría

## Portada

La portada de Administración (`/admin/`) agrupa las opciones en **bloques por área**, cada uno con su icono y su color: **Revisión**, **Catálogo**, **Imagen e IA**, **Vídeos y música**, **Compartir** y **Sistema** (solo superadmin). Cada opción es una fila con su icono, un dato en una línea y, si hay algo pendiente, una insignia. Arriba, la tarjeta **«Requiere atención»** reúne un chip por cada aviso activo (escaneos por revisar, fechas incoherentes, canciones con error, avisos del archivo…) que lleva a su pantalla; sin avisos, «Todo en orden». Al final, la actividad reciente. Una opción o un aviso solo se ven si se tiene permiso para su pantalla. Detalle en [nueva portada de Administración](admin-home-redesign.md).

## Cola de revisión

**Todo escaneo** (escaneos, fotos sueltas y tomas del móvil) entra en la cola al procesarse (`Scan.reviewed = False`), y **sus fotos no se pueden catalogar hasta que un administrador lo marca como correcto**: mientras tanto no aparecen en la galería, Inicio, búsquedas, vídeos, juegos ni avisos, y su vista de foto da 404 a quien no es administrador (el administrador sí la abre, para recortarla o girarla). Los escaneos dudosos (`needs_review`) muestran sus motivos; los demás, «Sin dudas en la detección». Cada recorte de la cola abre su vista de foto. El administrador puede marcar el escaneo como correcto o descartar recortes erróneos. Reprocesar un escaneo lo devuelve a la cola y vuelve a ocultar todas sus fotos. Quien subió el escaneo ve «Pendiente de revisión» en «Mis subidas», y el aviso del escaneo con el escáner («N fotos por revisar») lleva a la cola. El trabajo del `worker` (caras, huellas, duplicados, modo de color) se hace igualmente al procesar. Un recorte concreto se corrige con el editor de recorte ([ajuste manual del recorte](scanner.md#ajuste-manual-del-recorte)); una foto que la detección no encontró se añade con «Añadir foto» ([añadir una foto a mano](scanner.md#añadir-una-foto-a-mano)); para rehacer todo el escaneo, el botón «Reprocesar» (o `process_scans --force`).

En escritorio (≥ 1200 px) la cola muestra **un escaneo cada vez** ([diseño de escritorio](desktop-layout.md), 4.2): a la izquierda la lista de escaneos pendientes (`?scan=` elige uno), en el centro el escaneo con sus recortes numerados (azul si están bien, ámbar con aviso) y a la derecha la lista de recortes con girar, «Ajustar el recorte» (el editor vuelve a la cola al guardar), Descartar y Borrar, y abajo «Aceptar los N» y «Siguiente». Teclas: **A** acepta, **→** pasa al siguiente y **1–9** seleccionan un recorte.

**Borrar** (solo administradores, con confirmación): una foto (desde la cola o la vista de foto) o un escaneo entero con todas sus fotos (cola o panel «Escaneo de origen»). Se eliminan caras, propuestas, votos y las personas, tipos de evento o ubicaciones provisionales que solo existían por ellas. Al borrar un escaneo su original se aparta en `scans/deleted/` (nunca se borra), y ese fichero o un reescaneo se pueden volver a procesar. La web solo cambia la base de datos; los ficheros los limpia el `worker` desde una cola (`FileCleanup`). Todo queda en la auditoría.

## Anécdotas con avisos

**Administración → Anécdotas con avisos** (solo administradores, fila del bloque Revisión con el número pendiente): las [anécdotas](anecdotes.md) con un aviso de protagonistas incorrectos que su autor no ha respondido en 14 días, o cuyo autor ya no está. El administrador corrige los protagonistas (se resuelven los avisos) o los mantiene (se descartan).

## Limpiar personas

**Administración → Catálogo → «Limpiar personas»** (`/admin/people/cleanup/`, solo administradores), con tres pestañas: **Candidatas** (personas con 1 o 2 fotos, sin relaciones, sin usuario vinculado ni nada más que las sostenga; se eliminan de una en una o en lote, o se marcan «Mantener»), **Provisionales** (sin votar desde hace más de 90 días) y **Papelera** (las eliminadas en los últimos 30 días, con «Recuperar»). Una persona también se elimina desde el menú ⋮ de su ficha. Ver [eliminar personas](delete-persons.md). Queda en la auditoría: `person.delete`, `person.restore`, `person.keep`, `face.ignore` y `face.unignore`.

## Música

**Administración → Música** (solo administradores): estado de Navidrome y Jamendo, espacio de la música importada, catálogo de etiquetas de música, importador de Jamendo (vista previa, confirmación, progreso con pausa) y canciones importadas (cambiar etiquetas, eliminar, reintentar). Ver [música etiquetada](music-tags.md). Queda en la auditoría: `music.import_start`, `music.song_delete`, `music.tag_edit`, `music.tag_rename`.

## Coloreado y restauración

**Administración → Coloreado y restauración** (solo administradores): fotos por modo de color, versiones en color y restauradas, espacio que ocupan, tareas en cola y en marcha, y los lotes de coloreado y de restauración con su progreso. Desde aquí se restauran en lote todas las fotos «Para restaurar». Ver [coloreado](colorize.md) y [restaurar fotos](restore.md). Queda en la auditoría: `colorize.batch`, `restore.batch`, `restore.request`, `restore.cancel`.

## Archivo y copias

Pantalla **«Archivo y copias»** (`/admin/archive/`, solo superadmin; antes la tarjeta «Copias de seguridad» de la portada), a la que se llega desde el bloque Sistema de la portada: estado del [archivo en Google Drive](drive-storage.md) (montado, ficheros pendientes de subir, errores, última comprobación semanal y prueba de restauración), espacio de la cuenta de Google, caché y espacio libre del SSD, la [copia de la base de datos](remote-backup.md) y la copia nocturna en los discos. Botones «Comprobar conexión», «Hacer copia ahora», «Copiar a los discos ahora» y «Probar restauración», que ejecuta el `worker` y que vuelven a esta pantalla. Los avisos activos se muestran arriba de la pantalla, también como chips en «Requiere atención» de la portada (con «La última copia local/externa ha fallado»), y llegan una vez por situación a los superadmin.

## Webs para la familia

**Administración → Webs para la familia** (solo administradores): una web estática por rama de la familia, con las fotos y el árbol del círculo de sus personas semilla. Antes de cada generación se revisa qué sale (resumen, círculo, fotos con gente de fuera, todas las fotos, nombres y excluidas) y se quita lo que no se quiera; el `worker` la genera y se descarga como ZIP. Ver [webs para la familia](family-sites.md). Queda en la auditoría: `family_site.create`, `family_site.update`, `family_site.delete`, `family_site.build` (con el número de fotos y personas) y `family_site.download`.

## IA de pago

**Administración → IA de pago** (solo administradores, y solo si el motor está configurado): estado de la IA de Google, presupuesto del mes, cola y lotes, últimas peticiones, «Reanudar» y las pruebas de `ai_edit_trial`. Ver [restaurar y colorear con IA de Google](ai-editing-gemini.md). Queda en la auditoría: `ai_edit.now`, `ai_edit.resume`, `ai_edit.trial_saved`.

## Auditoría

Toda creación de propuesta (también de relación, [árbol genealógico](family-tree.md)), voto, decisión de administrador, fusión de personas y acción de gestión de usuarios queda registrada con usuario y fecha (tabla `AuditLog`).

**Pantalla «Auditoría»** (`/accounts/audit/`, solo superadmin; enlazada desde Usuarios con un botón «Actividad» por usuario, desde la ficha de cada usuario y desde Administración): línea de tiempo de todo lo registrado, filtrable con chips por **usuario**, **evento** (uno concreto o una categoría entera: Catalogación, Fotos, Escaneos y subidas, Personas, Usuarios y accesos, Avisos, Administración) y **periodo** (hoy, 7 días, 30 días, este año). Cada entrada muestra un texto legible, un enlace al objeto si sigue existiendo (o su nombre con «ya no existe») y sus detalles. Incluye los inicios de sesión y los intentos fallidos registrados por django-axes (`AXES_ENABLE_ACCESS_FAILURE_LOG`). Filtrando por un usuario aparece su resumen (propuestas por estado, votos a favor y en contra, subidas, escaneos, acciones e inicios de sesión) y las pestañas Historial, Propuestas y Votos. Toda acción que se registre en el código debe tener su etiqueta en el catálogo de eventos (lo comprueba un test).

Las propuestas de evento registran también su acción (`add`, `replace`, `remove`) y el evento de la foto al que se refieren, y su texto lo dice («Quitar el evento …», «Cambiar el evento por …»; [varios eventos por foto](multiple-events.md)).
