# Scripts para agentes

Utilidades de desarrollo que usan los agentes (y cualquiera) para tareas repetitivas. No se usan en producción ni están en la imagen Docker.

| Script | Para qué |
|---|---|
| `po_untranslated.py` | Lista en JSON las entradas del `.po` vacías o *fuzzy*. |
| `po_fill.py` | Aplica un JSON de traducciones a esas entradas, sin tocar las existentes. |
| `seed_demo.py` | Rellena una base de datos local desechable con usuarios, escaneos, fechas y propuestas de ejemplo. |
| `fake_navidrome.py` | Navidrome falso (API de Subsonic) que sirve las canciones de una carpeta, para probar la música de los vídeos sin el servidor real. |
| `colorize_file.py` | Colorea un fichero con el motor de coloreado (`--saturation`, `--engine`) para probarlo con fotos reales. |
| `convert_ddcolor.py` | Regenera `models/colorization_ddcolor_tiny.onnx` (motor opcional `ddcolor`, precisión mixta) desde el código y los pesos de los autores, en un contenedor desechable con PyTorch (ver su cabecera). |
| `convert_zhang2016.py` | Regenera `models/colorization_zhang2016.onnx` desde los pesos de los autores, en un contenedor desechable con PyTorch (ver su cabecera). |
| `add_icons.py` | Añade iconos de Material Symbols (Rounded 400) al sprite `static/img/icons.svg` que usa `{% icon %}` (ver su cabecera). |
| `setup_ui.sh` | Prepara una vez Playwright (paquete fijado en `package.json`, navegador en `.cache/ms-playwright`) para `ui_check.mjs` y `notification_icons.mjs`. No hace nada si ya está. |
| `ui_check.mjs` | Recorre las pantallas con Playwright a 320–1440 px, en claro/oscuro y es/en: hace capturas y detecta scroll horizontal y textos cortados. `UI_PAGES`, `UI_FLOWS`, `UI_WIDTHS` y `UI_VARIANTS` lo limitan a lo tocado. |
| `screen_urls.py` | Lista todas las páginas completas de la aplicación (cada ruta, con el primer id que responda, y la foto también en «Editar») sobre la base de demo. |
| `shell_audit.mjs` | Con esa lista, comprueba en todas las pantallas el marco de escritorio (≥ 1200 px): barra lateral a la izquierda, avatar visible al pie, título sin pisar el buscador y sin scroll horizontal. Hace una captura de cada una. |
| `test_plan.py` | Dice qué niveles de tests ejecutar según los ficheros cambiados (`--run` los ejecuta). Ver «Tests» en `AGENTS.md`. |

## Flujo de traducciones

```bash
docker run --rm -v "$PWD":/app -w /app -e DJANGO_DEBUG=1 phototag:test \
  python manage.py makemessages -l en --no-obsolete --ignore=.venv --ignore=tests --ignore=scripts
python scripts/agents/po_untranslated.py locale/en/LC_MESSAGES/django.po > /tmp/todo.json
# … rellenar /tmp/todo.json …
python scripts/agents/po_fill.py locale/en/LC_MESSAGES/django.po /tmp/todo.json
docker run --rm -v "$PWD":/app -w /app/locale/en/LC_MESSAGES phototag:test \
  msgfmt --check -o django.mo django.po
```

## Revisión visual

```bash
export DJANGO_DEBUG=1 DATA_DIR=/tmp/phototag-demo DATABASE_URL=sqlite:////tmp/phototag-demo/db.sqlite3
python manage.py migrate && python scripts/agents/seed_demo.py
python manage.py runserver 127.0.0.1:8765 &
node scripts/agents/ui_check.mjs http://127.0.0.1:8765 /tmp/ui-shots
```

Para un cambio que toca pocas pantallas basta con esas, a 390 y 1440 px y en una variante (segundos en lugar de minutos):

```bash
UI_WIDTHS=390,1440 UI_VARIANTS=light-es UI_PAGES=/admin/,/admin/people/cleanup/ UI_FLOWS=adminHome \
  node scripts/agents/ui_check.mjs http://127.0.0.1:8765 /tmp/ui-shots
```

Playwright se prepara una sola vez con `scripts/agents/setup_ui.sh`: el paquete queda en `scripts/agents/node_modules` y el navegador en `.cache/ms-playwright` (ambos ignorados por git). Ahí no se borran al reiniciar, como en `/tmp`, ni los elimina otro `playwright install` de la máquina. Para cambiar de versión, edita `package.json` y vuelve a ejecutar el script.
