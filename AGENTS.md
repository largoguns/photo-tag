# PhotoTag — Instrucciones para agentes

Este fichero define **cómo trabajar** en el proyecto. **Qué** construir está en la especificación, `docs/spec/`, que es la fuente de verdad: stack, arquitectura, modelo de datos, seguridad, despliegue y criterios de aceptación. Está dividida por capacidad: `docs/spec/README.md` es el índice (contexto, arquitectura y qué contiene cada fichero) y cada funcionalidad tiene su fichero.

## Antes de cada tarea

- Lee el índice `docs/spec/README.md` y solo los ficheros de la especificación que correspondan a la tarea; sigue sus enlaces cuando remitan a otra capacidad.
- Si algo no está en la especificación o es ambiguo, pregunta antes de decidir. No inventes requisitos.
- Pregunta antes de añadir dependencias que no figuren en la especificación.
- No modifiques `docs/spec/` salvo que se te pida expresamente. Cuando se te pida, cambia solo el fichero de la capacidad afectada; una funcionalidad nueva va en un fichero propio con su fila en el índice.
- Implementa solo lo que se te pida; si es un change request, sigue sus pasos sin replantearlo.

## Comandos

```bash
docker compose up --build                                  # levanta web, worker y db
docker compose exec web python manage.py migrate
docker compose exec web python manage.py process_scans     # procesa escaneos pendientes
pytest                                                     # smoke + unitarios (sin los pesados)
python scripts/agents/test_plan.py                         # qué ejecutar según lo cambiado
ruff check . && ruff format --check .                      # linting y formato
scripts/agents/setup_ui.sh                                 # una vez: Playwright para ui_check.mjs
```

## Tests

Hay niveles, y cada cambio ejecuta solo los que le tocan:

| Nivel | Qué cubre | Cuándo |
|---|---|---|
| **smoke** (`-m smoke`) | Ajustes de seguridad, estáticos, PWA, traducciones completas, el worker arranca | Siempre (va dentro de `pytest`) |
| **unitarios** (`pytest`) | Servicios y vistas sin procesado real de imagen ni vídeo | Siempre |
| **funcionalidad** (`pytest tests/…/test_x.py`) | Los ficheros de tests de lo que se está haciendo | Mientras se desarrolla y al terminar |
| **image** (`-m image`) | Recortes, color, caras, escaneo con el móvil, coloreado con modelos | Solo si cambian `scanner/services/`, motores de imagen, `models/`… |
| **video** (`-m video`) | Vídeos renderizados de verdad con ffmpeg | Solo si cambian `videos/services/` |
| **migration** (`-m migration`) | Migraciones de datos hacia delante y atrás | Solo si cambia una migración |

- `pytest` sin argumentos deja fuera `image`, `video`, `migration` y `slow`; nombrar un fichero los incluye, y `pytest --heavy` lo ejecuta todo (la imagen de test lo hace así).
- `scripts/agents/test_plan.py` mira los ficheros cambiados y dice qué niveles ejecutar (`--run` los ejecuta).
- Un test nuevo que procese imágenes o vídeo de verdad (más de ~1 s) lleva su marca `image` o `video`.
- La suite completa (`--heavy`) se pasa antes de desplegar o tras cambios amplios (dependencias, `Dockerfile`, ajustes), no en cada cambio.

Una tarea no está terminada hasta que pasan los niveles que le tocan, `ruff` no da errores y, si toca la interfaz, se han revisado **las pantallas tocadas** en **móvil (390 px) y escritorio (1440 px)** con `scripts/agents/ui_check.mjs` (`UI_PAGES`, `UI_FLOWS`, `UI_WIDTHS=390,1440`). El recorrido completo (todas las pantallas, seis anchos, claro/oscuro) queda para cambios de estilo generales.

Los scripts auxiliares (traducciones, datos de demo, revisión visual) están en `scripts/agents/`; úsalos y amplíalos ahí en lugar de crear scripts temporales fuera del repositorio.

## Convenciones de código

- Código, identificadores, comentarios y commits en **inglés**; textos de la interfaz en **español**, siempre marcados para traducción (`{% translate %}`, `{% blocktranslate %}`, `gettext`/`gettext_lazy`).
- Todo texto nuevo de la interfaz se traduce al inglés en `locale/en/LC_MESSAGES/django.po` y se recompila el `.mo` (ambos se commitean; ver README). `tests/test_ui.py` falla si queda alguna entrada sin traducir.
- La lógica de negocio (votación, recorte, exportación) va en módulos de servicio testeables, no en las vistas.
- Cada funcionalidad nueva incluye sus tests.
- Toda funcionalidad nueva se da de alta en `phototag/features.json` (ver `docs/spec/feature-usage.md`) con sus vistas y, si algo solo pasa en el navegador, sus eventos `PhotoTag.track(...)`. `tests/test_feature_usage.py` falla si una vista con nombre no pertenece a ninguna funcionalidad ni a `EXCLUDED_VIEWS`.
- Cuando una tarea añade o cambia algo que **los colaboradores** notarán en la aplicación, añade una entrada a `phototag/whats_new.json` (ver `docs/spec/whats-new.md`): `seq` siguiente, textos en español e inglés para la familia, sin términos técnicos, y diciendo dónde está. No añadas entradas para cambios internos ni de administración. Inclúyela en el commit de la funcionalidad y muéstrame el texto al proponer los commits.
- **Todo cambio de la interfaz se implementa para escritorio y para móvil, y debe ser cómodo de usar en ambos**, no solo «que quepa»:
  - objetivos táctiles de 44 px o más y sin scroll horizontal;
  - en móvil, hojas inferiores y botones al alcance del pulgar en lugar de menús o controles pequeños;
  - en escritorio se aprovecha el ancho (columnas, paneles laterales) en vez de estirar la vista de móvil.

  Cumple además los requisitos de responsive de `docs/spec/ui.md`.

## Reglas que nunca se rompen

Resumen de `docs/spec/security.md`, que manda en caso de duda:

- Ningún secreto en el código ni en el repositorio: siempre variables de entorno.
- Toda vista e imagen exige sesión iniciada; las imágenes nunca se sirven como estáticos públicos.
- `db` y `worker` no publican puertos. `db` nunca tiene salida a internet; `web` (red `edge`) y `worker` (red `egress`) sí, para el túnel y las notificaciones push.

## Commits

- Formato [Conventional Commits](https://www.conventionalcommits.org/): `<type>(<scope>): <description>`.
  - Tipos: `feat`, `fix`, `refactor`, `test`, `docs`, `style`, `chore`, `build`, `ci`, `perf`.
  - Scopes: `scanner`, `catalog`, `voting`, `accounts`, `exporter`, `videos`, `ui`, `deploy`, `docs`.
  - Cambios incompatibles: `!` tras el scope y pie `BREAKING CHANGE:`.
- Mensajes simples: solo la línea de Conventional Commit, sin cuerpo ni descripción adicional.
- **Nunca añadas `Co-Authored-By`** ni ninguna otra línea de atribución a los commits.
- Al terminar un cambio con entidad de funcionalidad nueva, **propón los comandos git** agrupados en commits atómicos por propósito:

  ```bash
  git add scanner/
  git commit -m "feat(scanner): detect faces in cropped photos with YuNet"

  git add tests/scanner/
  git commit -m "test(scanner): add synthetic scans for face detection"
  ```

- Propón los comandos git en un único bloque, sin explicar cada commit.
- Para cambios menores basta con un único commit.
- **No ejecutes `git commit`, `git push` ni el deploy por tu cuenta.** Solo cuando el usuario lo pida explícitamente o lo acepte cuando se lo preguntes (ver `CLAUDE.md` para Claude Code).
