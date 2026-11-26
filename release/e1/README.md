# Paquete E1 · Inventario de mesa (solo lectura de balanza compartida)

Este paquete es una actualización separada de la distribución de Producción.
El proceso E1 consulta `GET http://127.0.0.1:5050/api/balanza/status` y
`GET http://127.0.0.1:5050/api/balanza/ultimo-peso`; después reclama la
medición con `POST /api/balanza/lecturas/claim` usando propósito
`INVENTARIO` y actor `ESTACION-1-INV`. El productor persiste el mismo
`reading_id` con estado consumido, por lo que Producción y E1 no pueden
confirmar el mismo ticket, incluso tras un reinicio. Al seleccionar una manga,
E1 conserva el `reading_id` visible; si el siguiente intento aún trae el mismo
ticket responde «Esperando una nueva lectura de la balanza» y no reclama el
peso. Cuando el stream publica un `reading_id` nuevo, la captura puede
reintentarse sin un umbral humano de cinco segundos. No abre COM4, no inicia
otro lector y no detiene el servicio productivo.

## Identidad y configuración pendiente

- Dispositivo Central previsto: `MESA-ESTACION-1`.
- Actor previsto: `ESTACION-1-INV`.
- La URL Central y el `Authorization: Bearer` dedicado deben ser entregados
  por Sistemas; esta entrega no contiene ni imprime secretos.
- El launcher debe recibir el token solo mediante `MESA_CENTRAL_TOKEN` en el
  proceso del usuario autorizado. No se escribe `.env`, Git, logs ni la UI.
- El usuario Windows de la PC de balanza no está acreditado en la guía privada;
  `esteb` corresponde a ESULCA y no debe asumirse como usuario de la estación.

## Actualización y rollback

`Build-E1.ps1` genera `E1Inventario.exe`, el launcher y un manifiesto SHA-256.
La instalación propuesta conserva cada versión en
`%LOCALAPPDATA%\EnvaPeru\E1Inventario\versiones\<hash>` y mantiene un puntero
`active.json`. No se despliega desde este checkout.

Para rollback, detener únicamente el proceso E1, seleccionar el directorio de
la versión anterior en `active.json` y ejecutar el launcher anterior. No se
revierte ni reinicia `PESAJE-PLANTA-01`; antes de cualquier cambio real se debe
respaldar la SQLite de Inventario y conciliar operaciones pendientes.

## Gate operativo

`physical_uat: pending` y `release_constraint: no_habilitar_en_planta`.
Faltan contrato Central para `MESA-ESTACION-1`/`ESTACION-1-INV`, provisión
DPAPI del token por el usuario Windows autorizado, UAT física y confirmación de
la identidad visible de la balanza en planta. El arbitraje solo entra en vigor
cuando la release productiva que expone `reading_id` y `/lecturas/claim` esté
instalada y verificada; sin ese contrato el adaptador E1 rechaza capturas. La
trama continua no acredita por sí sola si varias líneas son un ticket o varias
mediciones: se requiere evidencia de ticket/handshake de la balanza antes de
habilitar el uso físico.
