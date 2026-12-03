# Equipo y normas (común a los dos repos)

## Quiénes
Grupo 4 del máster MUAECI (Deusto), cuatro personas, cuentas de GitHub: `godzilin`, `danigtrz31`, `diegohrts`, `serjav`. Todas tienen `push` y son propietarias de todo el código (`.github/CODEOWNERS`).
El reparto de tareas por ID (1.x = PBL 1, 2.x = PBL 2), las horas y las fechas están en el documento *Seguimiento y control de versiones PBL Redes* (unidad compartida «Grupo4 MUAECI»). **No inventar quién es dueño de qué ID: mirar ese documento o preguntar.**

## Dos repos, dos PBL
| Repo | PBL | Ramas | Contenido |
|---|---|---|---|
| `PBL-Vision-Robotica-y-Redes` | PBL 1 | `pbl1/<ID>-tema` | Pasarelas Visión y Robot, servidor TLS, web de supervisión, y `vision/` (programa HALCON, puente, web 3D) |
| `PBL-Automa-y-Redes` | PBL 2 | `pbl2/<ID>-tema` | `CPLabCore/` (librería TIA Portal) y `pasarela/` (UDP, InfluxDB, Grafana) |

## Calendario
Commits de control C0..C8 (lunes y jueves a las 20:00; C0 = 23/11/2026, C8 = 20/12/2026). Etiquetas `h1`, `h2`, `h3` tras cada seguimiento y `v1.0` en la entrega. **Entrega de ambos PBL: 21/12/2026.**

## Git
- `main` solo recibe fusiones por pull request. Una rama por tarea.
- Commits `tipo(ID): descripción` con `feat`, `fix`, `docs`, `test` o `chore`; ejemplo `feat(1.3): servidor reenvía el ciclo completo`. Plantilla: `git config commit.template .gitmessage`.
- Un commit por persona y semana como mínimo. El historial de Git de cada miembro se evalúa: cada uno hace sus propios commits con su identidad de Git.
- Revisión: cada PR lo revisan los otros tres; cada revisor deja una frase con lo que entiende que hace y una duda. Se fusiona cuando aprueba el revisor principal y los otros dos lo han leído y comentado.
- Los repos son **públicos**. Nunca subir claves privadas, contraseñas, `.env`, certificados, DNI, correos ni datos personales. La configuración real va en ficheros ignorados; solo se versiona el ejemplo (`ejemplo.ini`).

## Por confirmar por el grupo
- Si los commits van sin línea `Co-Authored-By` de la IA (godzilin ya lo hace así). Hasta que se decida, cada persona sigue su criterio, pero **la IA nunca firma por su cuenta con la identidad de otro**.
- Quién mantiene `contexto/comun/` (propuesta: godzilin).
