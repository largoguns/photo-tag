# Gamificación (app `gamification`)

Para animar a la familia a subir, proponer y votar. **Solo participan los colaboradores**; el superadmin (y el rol administrador, que se deprecará) no puntúan.

- **Puntos por resultados**, nunca por clics (tabla `ScoreEvent`, única por usuario, motivo y objeto: nada puntúa dos veces):

| Motivo | Puntos |
|---|---|
| Foto subida y procesada (no si es posible duplicado; se retira si se descarta o se borra) | 5 |
| Identidad aceptada (10 si venía de una sugerencia automática) | 20 |
| Fecha, evento o ubicación aceptados (añadir o cambiar un evento; también la fecha de nacimiento o fallecimiento de una persona, [fechas de vida](life-dates.md)) | 10 |
| Evento quitado ([varios eventos por foto](multiple-events.md)) | 5 |
| Cara nueva aceptada | 15 |
| Falso positivo aceptado | 5 |
| Relación aceptada (añadir o quitar, [árbol genealógico](family-tree.md)) | 10 |
| Honorífico o apodo aceptado (poner, añadir o quitar, [honorífico y apodos](people.md#honorífico-y-apodos)) | 5 |
| Primera identidad aceptada de una persona en todo el álbum | +15 |
| Voto que coincide con el resultado (tope de 20 puntos de votos al día) | 2 |
| Acierto en el quiz familiar ([quiz familiar](quiz.md); 3, 2 o 1 según la rapidez en los de contrarreloj; solo los 3 primeros quizzes de cada tipo al día) | 1 |
| Pleno en un quiz (10 de 10) | +10 |
| Historia contada ([historias contadas](voice-stories.md); audio de 20 s o texto de 200 caracteres, una por foto) | 10 |
| Foto de hoy alineada ([antes y ahora](then-and-now.md), una por foto antigua) | 15 |
| Anécdota publicada ([anécdotas](anecdotes.md); 100 caracteres o más, como mucho 3 al día; se retira si se borra) | 10 |
| Anécdota narrada ([anécdotas narradas](anecdote-videos.md); con la narración lista, una vez por anécdota: 15 en total con la de publicarla) | +5 |
| Alguien acierta tu anécdota en el quiz (como mucho 5 por anécdota) | 1 |

  No cuenta el +1 automático del autor. Rechazar no resta, pero baja el **acierto** (aceptadas / cerradas). Si una propuesta aceptada la sustituye después otra, sus puntos se retiran; al borrar una foto se retiran los de la foto, sus propuestas y sus votos. Un fallo al puntuar nunca interrumpe la votación ni el procesado.
- **Niveles**: 21, en tres vueltas completas de cinturones (blanco a negro, sin estrella, con ★ y con ★★). El 21 es el máximo.

  | Nivel | Puntos | Nombre | Cinturón |
  |---|---|---|---|
  | 1 | 0 | Curioso | Blanco |
  | 2 | 50 | Aprendiz de archivero | Amarillo |
  | 3 | 150 | Archivero | Naranja |
  | 4 | 400 | Detective de familia | Verde |
  | 5 | 900 | Cronista | Azul |
  | 6 | 1 800 | Memoria de la familia | Marrón |
  | 7 | 3 500 | Guardián del álbum | Negro |
  | 8 | 5 000 | Rastreador de raíces | Blanco ★ |
  | 9 | 6 500 | Restaurador de recuerdos | Amarillo ★ |
  | 10 | 8 000 | Historiador de la familia | Naranja ★ |
  | 11 | 10 000 | Custodio de generaciones | Verde ★ |
  | 12 | 12 000 | Narrador del linaje | Azul ★ |
  | 13 | 14 500 | Maestro archivero | Marrón ★ |
  | 14 | 17 000 | Gran cronista | Negro ★ |
  | 15 | 20 000 | Sabio de la familia | Blanco ★★ |
  | 16 | 23 500 | Guardián del legado | Amarillo ★★ |
  | 17 | 27 000 | Memoria viva | Naranja ★★ |
  | 18 | 31 000 | Alma del álbum | Verde ★★ |
  | 19 | 35 500 | Leyenda de la familia | Azul ★★ |
  | 20 | 40 000 | Raíz de la familia | Marrón ★★ |
  | 21 | 45 000 | Corazón del álbum | Negro ★★ |

  El nivel sale siempre de los **puntos totales**: quien ya los tenía está en su nivel desde el despliegue, sin rehacer ni recortar puntos. **Aviso de estreno** (una sola vez, `manage.py announce_new_levels`, que también ejecuta una migración de datos): a cada colaborador que con los nuevos umbrales pasa del 7, un push con su nivel («¡Hay nuevos niveles! Con tus puntos ya eres nivel 9 · Restaurador de recuerdos ★», preferencia «Mis niveles y logros») y una [celebración](celebrations.md) de estreno. Una subida de varios niveles a la vez se anuncia una sola vez, con el más alto.
- **Logros** (`Achievement`, se anuncian una vez): Primera subida, Primera identificación, Detective (10/50/100 identidades), Cronista (10/50 fechas), Ojo de halcón (5 falsos positivos), Rescatista (25 fotos), Desempate (tu voto decide una propuesta), Genealogista (10/50 relaciones aceptadas), Cuentacuentos (10 historias contadas), Viajero en el tiempo (5 fotos de antes y ahora), Cuentacuentos de sobremesa (10 anécdotas publicadas) y Racha (7 días seguidos proponiendo o votando), y los del quiz familiar ([quiz familiar](quiz.md)).
- **Avisos**: push inmediato al subir de nivel o conseguir un logro (preferencia «Mis niveles y logros») y, dentro de la aplicación, una **[celebración](celebrations.md)** a pantalla completa que se acepta (preferencia «Celebrar en pantalla mis niveles y logros», activada por defecto).
- **Retos para subir de nivel** (preferencia propia, activada por defecto): a un colaborador que lleva 2 días sin proponer ni votar se le envía, como mucho cada `NOTIFY_CHALLENGE_DAYS` (3) días y fuera de las horas de silencio, el reto que más le motive, sin nombres de personas: que alguien le ha adelantado en el ranking de la semana (a cuántos puntos está), o cuántos puntos le faltan para el siguiente nivel y cuántas propuestas esperan su voto o cuántas fotos quedan por catalogar.
- **Cinturón**: el avatar de cada colaborador (menú, perfil y ranking) lleva un anillo con el color de su nivel, como los cinturones de un arte marcial (blanco, amarillo, naranja, verde, azul, marrón y negro), que se va llenando en el sentido de las agujas del reloj con el color del nivel siguiente según su progreso. El cinturón del nivel `n` es el color `((n − 1) mod 7)` y lleva `(n − 1) div 7` estrellas: al llegar al 8 el anillo vuelve a blanco con ★, y al 15 con ★★ (del 7 al 8 se llena de blanco). Las estrellas son una pequeña insignia dorada abajo a la derecha del avatar, sobre la superficie oscura del tema; el `title` del anillo lo dice («Nivel 9 · Restaurador de recuerdos · cinturón amarillo con una estrella · 40 %»). En el 21 el anillo está lleno. «Tu progreso» y la tarjeta de nivel muestran el nombre, el cinturón («Cinturón amarillo ★») y los puntos que faltan para el siguiente, o «Nivel máximo».
- **Ranking** (`/ranking/`, visible para todos): esta semana, este mes y total, con podio de los tres primeros. El detalle de puntos de cada colaborador solo lo ve el superadmin (pestaña «Puntos» de la auditoría).
- **Inicio**: tarjeta «Tu nivel» con el progreso y, para todos, la meta colectiva con mensajes al 25, 50, 75 y 100 % del álbum catalogado. Las caras **descartadas** ([eliminar personas](delete-persons.md#caras-descartadas)) cuentan como resueltas en ese progreso y no se proponen en los juegos. **Mi perfil**: «Tu progreso» con nivel, acierto y logros.
- `python manage.py rebuild_scores` recalcula todo desde el historial, sin avisos (al estrenar la función).
