# Usuarios y autenticación (app `accounts`)

## Autenticación

- Login local con **usuario y contraseña**. Sin federación (OAuth, SSO, Google, etc.).
- Las contraseñas se almacenan con el hasher por defecto de Django; nunca en claro.
- **Contraseña inicial genérica**: al crear un usuario, el superadmin le asigna una contraseña inicial (puede ser la misma para todos, configurable con `DEFAULT_USER_PASSWORD`). En el primer inicio de sesión el sistema **obliga a cambiarla** antes de acceder a cualquier otra pantalla (campo `must_change_password`).
- Al restablecer la contraseña de un usuario, vuelve a la contraseña genérica y se reactiva `must_change_password`.
- Cierre de sesión manual y caducidad de sesión configurable (`SESSION_COOKIE_AGE`, por defecto 30 días).

## Roles

| Rol | Permisos |
|---|---|
| **Superadmin** | Todo lo del administrador + gestión de usuarios (incluidos administradores) |
| **Administrador** | Tipos de evento, umbrales de votación, cola de revisión, fusión de personas, decisiones forzadas, exportación |
| **Colaborador** | Ver fotos, proponer y votar |

## Superadmin

- Se crea automáticamente en el primer arranque a partir de las variables `SUPERADMIN_USERNAME` y `SUPERADMIN_PASSWORD` si no existe ningún superadmin. Si ya existe, las variables se ignoran.
- Debe existir siempre al menos un superadmin activo: la aplicación impide desactivarlo, degradarlo o borrarlo si es el último.

## Módulo de gestión de usuarios

Accesible solo para el superadmin, dentro de la propia interfaz de PhotoTag (no usar el admin de Django para esto):

- Listado de usuarios con búsqueda, rol, estado (activo/inactivo) y fecha del último acceso.
- Crear usuario: nombre de usuario, nombre a mostrar, rol. Se le asigna la contraseña genérica.
- Editar nombre a mostrar y rol.
- Desactivar y reactivar usuarios (no se borran, para conservar su historial de propuestas y votos).
- Restablecer contraseña (vuelve a la genérica, ver [autenticación](#autenticación)).
- Opcional: vincular un usuario a una `Person` del catálogo («este usuario soy yo en las fotos»).

Todos los usuarios pueden cambiar su propia contraseña y su nombre a mostrar desde «Mi perfil».
