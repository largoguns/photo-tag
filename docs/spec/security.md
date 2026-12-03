# Seguridad (exposición pública vía Tailscale Funnel)

- Solo `web` es alcanzable desde `tailscale`. `db` y `worker` no publican puertos y están en una red Docker interna. El `worker` tiene además una red `egress` solo de salida para entregar las notificaciones push y subir la [copia externa](remote-backup.md) de la base de datos; `db` no tiene salida.
- `web` tampoco publica puertos en el host: `tailscale` accede por la red interna de Docker. No se abren puertos en el router.
- Configuración Django detrás de proxy: `SECURE_PROXY_SSL_HEADER`, `CSRF_TRUSTED_ORIGINS`, `ALLOWED_HOSTS` con el dominio público, cookies `Secure` y `HttpOnly`, `DEBUG=False`.
- Limitar intentos de login (`django-axes`: bloqueo tras 5 fallos durante 30 minutos).
- Validadores de contraseña de Django activos para la contraseña definitiva que elige cada usuario (longitud mínima 10).
- Sin registro abierto: solo el superadmin crea usuarios.
- Las imágenes se sirven a través de una vista Django que exige sesión, nunca como estáticos públicos.
- **[Mapa](map.md):** el navegador pide directamente a OpenStreetMap las teselas (`tile.openstreetmap.org`) y, en la ficha de una ubicación, las búsquedas (`nominatim.openstreetmap.org`). Solo envía el origen como referente (`strict-origin-when-cross-origin`) y el texto que busca el administrador; nunca fotos, personas ni otros datos del álbum. El servidor no se conecta a OSM.
- Todos los secretos (`DJANGO_SECRET_KEY`, contraseña de BD, `SUPERADMIN_PASSWORD`, `DEFAULT_USER_PASSWORD`, clave de autenticación de Tailscale) por variables de entorno en Portainer, nunca en el repositorio.
- La dirección de Funnel es pública y no hay una segunda capa de autenticación delante: la protección es el login de PhotoTag con `django-axes`. La IP del cliente para `django-axes` se toma de `X-Forwarded-For`, que Tailscale sobrescribe.
