# Webs para la familia

> Especificación de funcionalidad. Genera una **web estática** para compartir con otra rama de la familia (primos y sus descendientes), con solo sus fotos y su árbol. PhotoTag sigue siendo privado: nadie de fuera entra en la aplicación.

## Objetivo

Compartir el archivo con los primos sin abrirles PhotoTag ni enseñarles lo que no les toca: fotos recientes de la familia cercana, apodos, anécdotas o la catalogación en curso.

Un administrador elige a una o varias **personas semilla** (por ejemplo, la prima Pepita). PhotoTag calcula su **círculo familiar** a partir del árbol, reúne **las fotos en las que sale alguien de ese círculo**, y genera una web estática (HTML, imágenes y un poco de JavaScript) con esas fotos, sus versiones restaurada y coloreada, las personas y el árbol del círculo.

La web es una carpeta autocontenida: se puede abrir en local, comprimir o publicar donde se decida más adelante. **Dónde se publica queda fuera de esta especificación.**

## Principios

- **Lo que no se calcula como incluido no sale.** La web se construye solo a partir de una lista cerrada de fotos y de personas; nada se añade por defecto.
- **Solo datos aceptados**: personas identificadas, relaciones, fechas, eventos y lugares **aceptados** por votación. Nunca sugerencias ni propuestas abiertas.
- **Sin texto libre**: no salen notas de personas, apodos, honoríficos, anécdotas, historias de voz, preguntas, comentarios, pistas de coloreado ni descripciones de eventos. Es donde se cuelan los apodos y lo privado.
- **Revisión antes de generar**: el administrador ve qué fotos y qué nombres van a salir, y puede quitar lo que no quiera. Sus exclusiones se recuerdan.
- **Nada interno en la web**: ni identificadores de la base de datos, ni metadatos EXIF o GPS en las imágenes, ni rutas del NAS.
- Solo **administradores**.

## El círculo familiar

Para cada persona semilla, el círculo lo forman:

1. **La semilla.**
2. **Sus ascendientes**, todas las generaciones conocidas: padres, abuelos, bisabuelos… (progenitores en cadena y abuelos explícitos).
3. **Sus hermanos**, incluidos medios hermanos (los que da `kinship.siblings_of`).
4. **Los descendientes** de la semilla y de sus hermanos, todas las generaciones: hijos, sobrinos, nietos, sobrinos nietos…
5. **Las parejas** (relación `Pareja` aceptada) de cualquier persona de los puntos 1 a 4. Las **exparejas no**, salvo que se active «Incluir exparejas».

Con varias semillas, el círculo es la **unión** de los de cada una.

**No entran**, aunque sean familia: los tíos de la semilla (los hermanos de sus padres), sus primos y los descendientes de estos. Por ejemplo, si la semilla es una prima del administrador, ni el administrador, ni sus hermanos, ni sus padres son del círculo. Los abuelos comunes sí lo son.

Tampoco entran los padres de las parejas (consuegros) ni las relaciones sociales (amigos, padrinos, vecinos…).

El cálculo va en `catalog/services/family_circle.py`, sobre el grafo de `kinship.py` (una sola carga), y solo usa relaciones aceptadas o deducidas de ellas.

## Qué fotos entran

**Una foto entra si en ella sale, identificada y aceptada, al menos una persona del círculo.**

- Una foto en la que solo salen personas de fuera del círculo (por ejemplo, el administrador y sus hermanos) **nunca** entra.
- Si en la foto salen personas del círculo **y** de fuera, entra.
- Cuenta cualquier cara aceptada en la foto. Las fotos sin personas identificadas no entran.
- Solo fotos ya procesadas (no en curso ni descartadas).

**Filtros opcionales** de cada web:

- **Fecha de corte** (opcional, vacía por defecto): no entran las fotos con fecha aceptada posterior. Opción «Excluir también las fotos sin fecha» (desactivada por defecto). La revisión dice cuántas fotos sin fecha entran.
- **Excluir eventos**: ninguna foto de esos eventos.
- **Excluir personas**: ninguna foto en la que salga esa persona. Sirve, por ejemplo, para una expareja que no se quiera mostrar.
- **Excluir fotos sueltas**, desde la revisión.

Las exclusiones se guardan con la web y se aplican cada vez que se vuelve a generar.

## Nombres

- Salen los nombres de **todas las personas identificadas en las fotos incluidas**, sean o no del círculo. En el árbol solo aparece el círculo.
- Se usa **solo el nombre a mostrar** de la persona, sin honorífico y **nunca los apodos**, que son internos de la familia y no salen de PhotoTag. Es el mismo criterio que la [exportación a Immich](exporter.md).
- No hay campo nuevo: si un nombre no está bien, se corrige en la ficha de la persona, como siempre.

## Revisar y generar

### Administración → «Webs para la familia»

- Lista de webs con su nombre, semillas, número de fotos y personas, fecha de la última generación y estado.
- **«Nueva web»**: nombre de la web (por ejemplo, «Familia de Pepita»), una o varias semillas (búsqueda laxa de personas), «Incluir exparejas», fecha de corte opcional y «Excluir también las fotos sin fecha».

### Revisión (antes de cada generación)

Pantalla de la web, en pestañas:

1. **Resumen**: «Se incluirán 412 fotos y 23 personas del círculo; 57 fotos tienen además personas de fuera del círculo; 31 fotos no tienen fecha». Los números enlazan a cada lista.
2. **Círculo**: las personas del círculo agrupadas por parentesco con la semilla (ascendientes, hermanos, descendientes, parejas), con su avatar y el nombre que llevará. Sirve para detectar si falta o sobra alguien (normalmente, una relación sin aceptar en el árbol).
3. **Fotos con personas de fuera del círculo**: galería de las fotos incluidas en las que sale alguien que no es del círculo, ordenadas por el número de personas de fuera, con sus nombres. Cada foto tiene «Quitar de esta web». Es la lista que hay que mirar con calma.
4. **Todas las fotos**: galería con filtros por década y evento, con «Quitar de esta web» en cada foto y «Quitar evento» en cada evento.
5. **Nombres**: todas las personas que saldrán, con su avatar y el nombre que llevará, enlazadas a su ficha para corregir el nombre si hace falta.
6. **Excluidas**: fotos, eventos y personas excluidos, con «Volver a incluir».

Botón **«Generar web»**. Si desde la última generación hay fotos nuevas en la web (por catalogación nueva), la revisión lo avisa: «18 fotos nuevas desde la última vez», con su galería.

### Generación

- Tarea del `worker` (cola ligera, no compite con las pesadas), con progreso por HTMX.
- Escribe en `/data/export/webs/<slug>/` (carpeta nueva bajo la de exportación) y crea además `/data/export/webs/<slug>.zip`.
- **Descargar ZIP** desde la pantalla de la web, con sesión de administrador, como cualquier otra descarga de la aplicación.
- Reutiliza las imágenes ya reducidas de la generación anterior si la foto no ha cambiado (caché por hash del fichero de origen y de los parámetros), para que regenerar sea rápido.
- Se audita quién generó qué web y cuándo, con el número de fotos y personas.

## La web generada

### Estructura

```
index.html            Portada
personas/index.html   Personas del círculo
personas/<id>.html    Una persona y sus fotos
fotos/<id>.html       Visor de una foto
arbol.html            Árbol del círculo
decadas/<década>.html Fotos por década
eventos/<id>.html     Fotos de un evento
img/…                 Imágenes
assets/…              CSS, JS, iconos
robots.txt            Disallow: /
```

- **Identificadores opacos**: los `<id>` de fotos, personas y eventos son cortos y estables, derivados de un secreto propio de cada web (HMAC del id interno). No se puede deducir el id interno ni el número de fotos del archivo. Si se regenera, las URL se mantienen.
- **Enlaces relativos**: funciona igual abierta desde una carpeta local (`file://`), desde un ZIP descomprimido o desde cualquier servidor.
- **Sin dependencias externas**: nada de CDN, fuentes de Google ni analítica. CSS y JS propios y mínimos, con el estilo de PhotoTag (tokens oscuros, Roboto incluida en `assets/` si la licencia lo permite, o la fuente del sistema).
- `<meta name="robots" content="noindex, nofollow">` en todas las páginas, y `robots.txt` que lo bloquea todo.
- Interfaz en español, mobile-first (390 px y 1440 px), igual que la aplicación.

### Páginas

- **Portada**: nombre de la web, mosaico de fotos al azar del círculo (fijo en cada generación), accesos a Personas, Árbol, Décadas y Eventos, y la fecha de generación.
- **Personas**: el círculo, con avatar (recorte de cara de una foto incluida), nombre y años de vida si se conocen ([fechas de vida](life-dates.md)), agrupado por generación. Las personas de fuera del círculo no tienen página propia.
- **Persona**: avatar, nombre, años, parentescos dentro del círculo («Hija de…», «Pareja de…») y sus fotos incluidas, por fecha.
- **Visor de foto**:
  - la imagen, con el selector **«Original · Restaurada · Color»** si la foto tiene esas versiones (la restaurada que tenga, sea del motor que sea; y la coloreada del estilo marcado como preferido, o la más reciente), con el mismo fundido que la aplicación;
  - debajo, las personas que salen (las del círculo enlazan a su página) y, al tocar «Mostrar caras», sus recuadros con el nombre;
  - fecha aceptada (con su precisión: «Verano de 1974», «Hacia 1960»), eventos (solo el tipo, sin la descripción libre) y lugar aceptado (solo el nombre);
  - anterior y siguiente (dentro de la página desde la que se llegó), deslizamiento en el móvil y teclado.
  - En las versiones hechas con IA, la misma nota discreta que en la aplicación.
- **Árbol**: el árbol familiar **solo del círculo**, dibujado como SVG estático con el mismo diseño que el de la aplicación (`tree_layout.py`), centrado en la semilla, con todas las generaciones del círculo, sin propuestas ni nodos de fuera. Movimiento y zoom con el JS propio, y la alternativa «Ver como lista».
- **Décadas** y **Eventos**: galerías filtradas.

### Imágenes

- Fotos a 2048 px de lado mayor (JPEG calidad 85) y miniaturas a 400 px, para cada versión incluida. Avatares de 160 px.
- **Sin metadatos**: se reescriben sin EXIF, XMP, IPTC ni GPS.
- Las versiones son las mismas que se ven en la aplicación; la web nunca genera versiones nuevas.

## Datos

- `FamilySite`: nombre, slug, semillas (M2M a `Person`), `include_ex_partners`, `cutoff_date` (opcional), `exclude_undated`, secreto (para los ids opacos), creada por, fechas, último recuento de fotos y personas, estado de la última generación.
- `FamilySiteExclusion`: web, tipo (`photo`, `event`, `person`) y el objeto excluido, quién y cuándo.
- `FamilySiteBuild`: web, estado, progreso, fotos y personas incluidas, tamaño, error, inicio y fin. Guarda la lista de fotos incluidas para poder avisar de las nuevas.

## Tests

- **Círculo**, sobre una familia de demo de 4 generaciones:
  - entran la semilla, sus padres, abuelos, bisabuelos, hermanos, medio hermanos, hijos, sobrinos, nietos y las parejas de todos ellos;
  - **no** entran sus tíos, sus primos ni los descendientes de estos (la rama del administrador), los padres de las parejas ni las relaciones sociales;
  - las exparejas solo con la opción;
  - con dos semillas, la unión;
  - las propuestas abiertas no cuentan.
- **Fotos**: entra una foto con una persona del círculo; no entra una con solo personas de fuera; entra una mixta; la fecha de corte y «Excluir también las fotos sin fecha» funcionan; las exclusiones de foto, evento y persona se aplican y se recuerdan.
- **Nombres**: se usa el nombre a mostrar; nunca el honorífico ni los apodos.
- **Nada de lo privado en la salida** (búsqueda de texto en todos los ficheros generados): ni notas, ni apodos, ni descripciones de eventos, ni anécdotas, ni ids internos, ni rutas del NAS.
- Las imágenes generadas no llevan EXIF, XMP ni GPS.
- Todos los enlaces internos resuelven a ficheros existentes del paquete, y no hay ninguna URL absoluta externa.
- `noindex` en todas las páginas y `robots.txt`.
- El árbol solo contiene personas del círculo.
- Los ids opacos son estables entre generaciones y distintos entre webs.
- Regenerar reutiliza las imágenes sin cambios.
- Solo administradores ven y usan «Webs para la familia».
- Revisión visual de la web generada (portada, persona, visor con versiones y caras, árbol) y de las pantallas de revisión en 390 px y 1440 px.

## Criterios de aceptación

1. Con la prima Pepita como semilla, la web tiene las fotos de sus abuelos, padres, hermanos, sobrinos y parejas, y ninguna en la que solo salgan el administrador y sus hermanos.
2. La revisión enseña las fotos en las que, además, sale gente de fuera del círculo, y permite quitarlas antes de generar.
3. Ningún apodo, nota ni texto libre llega a la web.
4. La web funciona abriéndola desde una carpeta, sin internet, en el móvil y en el ordenador, con el árbol del círculo y el selector de versiones.
5. Generar otra web para otra rama es elegir otra semilla y pulsar «Generar».

## Fuera de alcance

- **Dónde y cómo se publica** la web y su control de acceso (contraseña, enlace con token, Tailscale…). Hasta entonces se reparte el ZIP.
- Que los familiares aporten datos o comenten desde la web.
- Incluir vídeos, historias de voz, anécdotas o textos revisados.
- Usuarios invitados dentro de PhotoTag.

## Cambios en otros ficheros

- `README.md`: fila para este fichero.
- `people.md`: los apodos y el honorífico nunca salen en las webs para la familia.
- `administration.md`: la sección «Webs para la familia».
- `family-tree.md`: el árbol se reutiliza para la web, limitado al círculo.
- `exporter.md`: la carpeta `/data/export/webs/`, separada de la de Immich (Immich no debe importarla: si la biblioteca externa apunta a `/data/export`, excluir `webs/` en sus patrones de exclusión, o mover la exportación de Immich a una subcarpeta; documentarlo en `docs/deployment.md`).
- `security.md`: qué sale en la web y qué nunca.
