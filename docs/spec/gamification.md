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
| Alguien acierta tu anécdota en el quiz (como mucho 5 por anécdota) | 1 |

  No cuenta el +1 automático del autor. Rechazar no resta, pero baja el **acierto** (aceptadas / cerradas). Si una propuesta aceptada la sustituye después otra, sus puntos se retiran; al borrar una foto se retiran los de la foto, sus propuestas y sus votos. Un fallo al puntuar nunca interrumpe la votación ni el procesado.
- **Niveles**: Curioso (0), Aprendiz de archivero (50), Archivero (150), Detective de familia (400), Cronista (900), Memoria de la familia (1800) y Guardián del álbum (3500).
- **Logros** (`Achievement`, se anuncian una vez): Primera subida, Primera identificación, Detective (10/50/100 identidades), Cronista (10/50 fechas), Ojo de halcón (5 falsos positivos), Rescatista (25 fotos), Desempate (tu voto decide una propuesta), Genealogista (10/50 relaciones aceptadas), Cuentacuentos (10 historias contadas), Viajero en el tiempo (5 fotos de antes y ahora), Cuentacuentos de sobremesa (10 anécdotas publicadas) y Racha (7 días seguidos proponiendo o votando), y los del quiz familiar ([quiz familiar](quiz.md)).
- **Avisos**: push inmediato al subir de nivel o conseguir un logro (preferencia «Mis niveles y logros»).
- **Retos para subir de nivel** (preferencia propia, activada por defecto): a un colaborador que lleva 2 días sin proponer ni votar se le envía, como mucho cada `NOTIFY_CHALLENGE_DAYS` (3) días y fuera de las horas de silencio, el reto que más le motive, sin nombres de personas: que alguien le ha adelantado en el ranking de la semana (a cuántos puntos está), o cuántos puntos le faltan para el siguiente nivel y cuántas propuestas esperan su voto o cuántas fotos quedan por catalogar.
- **Cinturón**: el avatar de cada colaborador (menú, perfil y ranking) lleva un anillo con el color de su nivel, como los cinturones de un arte marcial (blanco, amarillo, naranja, verde, azul, marrón y negro), que se va llenando en el sentido de las agujas del reloj con el color del nivel siguiente según su progreso.
- **Ranking** (`/ranking/`, visible para todos): esta semana, este mes y total, con podio de los tres primeros. El detalle de puntos de cada colaborador solo lo ve el superadmin (pestaña «Puntos» de la auditoría).
- **Inicio**: tarjeta «Tu nivel» con el progreso y, para todos, la meta colectiva con mensajes al 25, 50, 75 y 100 % del álbum catalogado. **Mi perfil**: «Tu progreso» con nivel, acierto y logros.
- `python manage.py rebuild_scores` recalcula todo desde el historial, sin avisos (al estrenar la función).
