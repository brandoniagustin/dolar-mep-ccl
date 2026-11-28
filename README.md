# Dólar MEP, cable y canje

Seguimiento del dólar MEP, el contado con liquidación (cable) y el canje con AL30 y GD30 a 24 hs en BYMA:
la evolución del día, con un precio cada 2 minutos, y el cierre diario desde el 1/1/2025.

## Archivos

- `index.html`: la página.
- `scripts/intradia.py` + `.github/workflows/intradia.yml`: **precios del día cada 2 minutos.** Un job de GitHub Actions arranca a las 10:40, queda prendido durante la rueda y toma el panel de Open BYMA Data cada 2 minutos hasta las 17:25. Guarda los datos en la rama `datos` (`intradia/hoy.json` y un archivo por día, los últimos 30).
- `scripts/actualizar.py` + `.github/workflows/actualizar.yml`: cierre diario. Corre de lunes a viernes a las 17:15 y 19:15 y guarda `data/series.json` en `main`.

## Cómo queda funcionando (todo en GitHub, gratis)

1. El repositorio tiene que ser **público**: así los minutos de Actions no tienen límite. En un repo privado, el intradiario (unas 6 h por rueda) se come los 2.000 minutos gratis del mes en menos de una semana.
2. **Settings → Pages**: rama `main`, carpeta `/` (root).
3. **Settings → Actions → General → Workflow permissions**: elegí **Read and write permissions**.
4. **Actions**: corré a mano **Actualizar datos** una vez para cargar la historia. El intradiario arranca solo en la próxima rueda (o con **Run workflow** durante la rueda).

## Cosas a saber

- **Demora:** el panel gratuito de BYMA tiene unos 20 minutos de demora. La página muestra la hora de la toma y la hora de la última operación que informa BYMA.
- **La página se actualiza sola** cada 2 minutos mientras está abierta. Lee los datos del día desde la API de GitHub, porque GitHub Pages tarda en publicar y limita cuántas veces por hora se publica.
- **Horarios de GitHub:** GitHub a veces atrasa los arranques programados. Por eso hay respaldos a las 13:00 y a las 15:00: si el de las 10:40 se atrasa, el día empieza un poco más tarde pero no se pierde entero. GitHub corta cada job a las 6 h; el script corta a las 5:45 y sigue el respaldo que quedó en espera.
- **Feriados:** si en una hora no cambia ningún precio, el script asume que no hubo rueda y descarta el día.
- **Dominio propio:** si publicás la página en un dominio que no es `usuario.github.io`, completá `<meta name="repo" content="usuario/repo">` en `index.html`.
- GitHub pausa los workflows programados si el repo pasa 60 días sin commits en `main`. El cierre diario hace un commit cada rueda, así que eso no debería pasar.
