-- 0040 · `valorNumero` entiende un monto como está escrito en el documento (NEX-666 «INC-H03», 2026-12-16).
--
-- La 0015 sacaba el número con un TRY_CAST del texto, que solo entiende «9048.00». Los montos se leen y se guardan como vienen en el papel
-- («$9,048.00»), así que su `valorNumero` quedaba en NULL: en staging, ni uno de los campos de dinero tenía número, y toda suma, comparación u orden por
-- monto de la Búsqueda salía vacía («¿Cuánto pagó el contratante en total por su recibo?» contestaba «—» con el recibo a la vista). Lo mismo los
-- valores finales de las ejecuciones («$38,744.00»).
--
-- Ahora, si el texto no es ya un número, se le quitan el signo de pesos, la moneda nacional escrita (PESOS, MXN, M.N.) y las comas de los miles. Es
-- prudente: solo cuenta si lo que queda es UNA cifra con las comas en su lugar. Se quedan en NULL, como antes:
--   · lo que trae dos montos o más («$466,666.7 $200,000.00») o texto de más («5,000 UMA», «$100,000.00 US dis. each accident»);
--   · otra moneda (USD, €): sumarla con pesos daría un total falso;
--   · los porcentajes y la coma decimal («1.234,50», «12,5»).
-- `valor` no cambia: sigue siendo el texto del documento. Lo que ya era número se queda igual. Mismas columnas, mismo aislamiento.
--
-- Medido antes de escribirla (solo lectura): de los 1,810 valores de staging ganan su número 177 y de los 1,487 de dev, 103; ninguno cambia el que tenía.

IF SCHEMA_ID('consulta') IS NULL
    THROW 51016, 'Falta el esquema consulta: lo crea el DBA (CREATE SCHEMA consulta AUTHORIZATION nexusOwner). Ver docs/solicitudes-dba.md §8.', 1;
GO

IF HAS_PERMS_BY_NAME(N'consulta', N'SCHEMA', N'ALTER') = 0
    THROW 51018, 'usrNexusDDL no tiene ALTER sobre el esquema consulta: falta GRANT ALTER ON SCHEMA::consulta TO usrNexusDDL. Ver docs/solicitudes-dba.md §8.', 1;
GO

CREATE OR ALTER VIEW [nexus].[vDatoExtraido]
AS
SELECT
    d.publicId AS documento,
    d.tenant AS organizacionGuid,
    o.name AS organizacion,
    d.originalName AS archivo,
    f.documentTypePublicId AS tipoDocumentalId,
    COALESCE(t.name, r.documentTypeName) AS tipoDocumental,
    -- La ruta completa (`domicilio.calle`, `socios[2].nombre`) y el nombre del campo hoja (`calle`, `nombre`).
    f.fieldPath AS campo,
    f.fieldName AS nombreCampo,
    -- La fila, en lo que se repite (`socios[2].nombre` → 2); NULL si el campo no se repite.
    f.recordIndex AS fila,
    f.valueNormalized AS valor,
    -- El número, también escrito como monto: «$9,048.00», «$ 25,569.91», «57,950 PESOS» (NEX-666).
    COALESCE(
        TRY_CAST(f.valueNormalized AS decimal(38, 6)),
        CASE
            -- Una sola cifra: el «$», si lo lleva, antes, y sin espacios en medio. Lo que sobre (una letra, un guion) lo rechaza el TRY_CAST.
            WHEN m.texto NOT LIKE N'%[0-9.,$]%$%'
                AND m.texto NOT LIKE N'%[0-9.,] %[0-9.,]%'
                -- Y si lleva comas, las de los miles: de una a tres cifras antes de la primera, tres después de cada una y ninguna tras el punto.
                AND (
                    CHARINDEX(N',', m.texto) = 0
                    OR (
                        (N'#' + m.texto LIKE N'%[^0-9,][1-9],%' OR N'#' + m.texto LIKE N'%[^0-9,][1-9][0-9],%' OR N'#' + m.texto LIKE N'%[^0-9,][1-9][0-9][0-9],%')
                        AND m.texto + N'#' NOT LIKE N'%,[^0-9]%' AND m.texto + N'#' NOT LIKE N'%,[0-9][^0-9]%'
                        AND m.texto + N'#' NOT LIKE N'%,[0-9][0-9][^0-9]%' AND m.texto NOT LIKE N'%,[0-9][0-9][0-9][0-9]%'
                        AND m.texto NOT LIKE N'%.%,%'
                    )
                )
                THEN TRY_CAST(REPLACE(REPLACE(REPLACE(m.texto, N'$', N''), N',', N''), N' ', N'') AS decimal(38, 6))
        END
    ) AS valorNumero,
    -- Solo fechas ISO (`2024-03-15`, que es como las normaliza la extracción); un rango como `2024-2034` queda NULL.
    CASE
        WHEN f.valueNormalized LIKE '[12][0-9][0-9][0-9]-[01][0-9]-[0-3][0-9]%' THEN TRY_CONVERT(date, LEFT(f.valueNormalized, 10), 23)
    END AS valorFecha,
    f.confidence AS confianza,
    f.pageNumber AS pagina,
    f.isCorrected AS corregido,
    -- Por qué no hay valor: `not_present` (no apareció), `illegible`, `below_threshold`, `extraction_error`. NULL si hay valor.
    f.nullReason AS motivoSinValor,
    r.finishedAt AS extraidoEn
FROM [nexus].[vEntityFactCurrent] f
JOIN [nexus].[documents] d ON d.documentId = f.documentId
JOIN [nexus].[extractionRuns] r ON r.runId = f.runId
LEFT JOIN [nexus].[documentTypes] t ON t.documentTypeId = f.documentTypeId
LEFT JOIN [nexus].[tenants] o ON o.guid = d.tenant
OUTER APPLY (
    -- Solo lo que puede ser un monto escrito (corto, con cifras y sin más letras que las de PESOS, MXN o M.N.), ya sin la moneda nacional.
    SELECT CAST(CASE
        WHEN f.valueNormalized LIKE N'%[A-Z' + NCHAR(160) + N']%'
            THEN REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(f.valueNormalized, NCHAR(160), N' '), N'PESOS', N''), N'MXN', N''), N'M.N.', N''), N'M.N', N''), N'MN', N'')
        ELSE f.valueNormalized
    END AS nvarchar(60)) AS texto
    WHERE LEN(f.valueNormalized) <= 40 AND f.valueNormalized LIKE N'%[0-9]%' AND f.valueNormalized LIKE N'%[$,A-Z]%'
        AND f.valueNormalized NOT LIKE N'%[^-0-9$., MNXPESO' + NCHAR(160) + N']%'
) m;
GO

CREATE OR ALTER VIEW [consulta].[vValorFinalDeEjecucion]
AS
SELECT
    e.ejecucion,
    e.expediente,
    e.nombreExpediente,
    e.organizacionGuid,
    e.proceso,
    e.nombreProceso,
    e.resultado AS resultadoEjecucion,
    e.caso,
    e.ejecutadaEn,
    e.esLaUltima,
    v.position AS orden,
    v.name AS valorFinal,
    -- valor (un dato), lista (varios) o veredicto (el Pasa / No pasa de una regla).
    v.kind AS forma,
    -- texto, numero, fecha o booleano; NULL en un veredicto.
    v.family AS familia,
    -- listo (tiene valor), sin_valores (estaba conectado y faltó el dato) o sin_conexion (no tenía nada conectado). Lo mismo, como lo dice la pantalla.
    v.status AS estado,
    CASE v.status WHEN 'listo' THEN N'Con valor' WHEN 'sin_valores' THEN N'Sin valor (faltó el dato)' ELSE N'Sin conectar' END AS situacion,
    -- Como se enseña: el valor; de una lista, sus elementos separados por coma; de un veredicto, «Pasa» o «No pasa». NULL si no tiene valor.
    v.valueText AS valor,
    CASE WHEN v.status = 'listo' AND v.kind = 'valor' AND v.family = 'numero' THEN
        COALESCE(
            TRY_CAST(v.valueText AS decimal(38, 6)),
            CASE
                -- Una sola cifra: el «$», si lo lleva, antes, y sin espacios en medio. Lo que sobre (una letra, un guion) lo rechaza el TRY_CAST.
                WHEN m.texto NOT LIKE N'%[0-9.,$]%$%'
                    AND m.texto NOT LIKE N'%[0-9.,] %[0-9.,]%'
                    -- Y si lleva comas, las de los miles: de una a tres cifras antes de la primera, tres después de cada una y ninguna tras el punto.
                    AND (
                        CHARINDEX(N',', m.texto) = 0
                        OR (
                            (N'#' + m.texto LIKE N'%[^0-9,][1-9],%' OR N'#' + m.texto LIKE N'%[^0-9,][1-9][0-9],%' OR N'#' + m.texto LIKE N'%[^0-9,][1-9][0-9][0-9],%')
                            AND m.texto + N'#' NOT LIKE N'%,[^0-9]%' AND m.texto + N'#' NOT LIKE N'%,[0-9][^0-9]%'
                            AND m.texto + N'#' NOT LIKE N'%,[0-9][0-9][^0-9]%' AND m.texto NOT LIKE N'%,[0-9][0-9][0-9][0-9]%'
                            AND m.texto NOT LIKE N'%.%,%'
                        )
                    )
                    THEN TRY_CAST(REPLACE(REPLACE(REPLACE(m.texto, N'$', N''), N',', N''), N' ', N'') AS decimal(38, 6))
            END
        )
    END AS valorNumero,
    CASE
        WHEN v.status = 'listo' AND v.kind = 'valor' AND v.family = 'fecha' AND v.valueText LIKE '[12][0-9][0-9][0-9]-[01][0-9]-[0-3][0-9]%'
            THEN TRY_CONVERT(date, LEFT(v.valueText, 10), 23)
    END AS valorFecha,
    CASE WHEN v.kind = 'lista' AND v.valueJson IS NOT NULL THEN (SELECT count(*) FROM OPENJSON(v.valueJson)) END AS elementos,
    -- De dónde salió, en palabras: «rfc · INE», «Igual a #1», «Valor fijo #2».
    v.origin AS origen
FROM [consulta].[vEjecucion] e
JOIN [nexus].[processRuns] r ON r.publicId = e.ejecucion
JOIN [nexus].[processRunFinalValues] v ON v.processRunId = r.processRunId
OUTER APPLY (
    -- Solo lo que puede ser un monto escrito (corto, con cifras y sin más letras que las de PESOS, MXN o M.N.), ya sin la moneda nacional.
    SELECT CAST(CASE
        WHEN v.valueText LIKE N'%[A-Z' + NCHAR(160) + N']%'
            THEN REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(v.valueText, NCHAR(160), N' '), N'PESOS', N''), N'MXN', N''), N'M.N.', N''), N'M.N', N''), N'MN', N'')
        ELSE v.valueText
    END AS nvarchar(60)) AS texto
    WHERE LEN(v.valueText) <= 40 AND v.valueText LIKE N'%[0-9]%' AND v.valueText LIKE N'%[$,A-Z]%'
        AND v.valueText NOT LIKE N'%[^-0-9$., MNXPESO' + NCHAR(160) + N']%'
) m;
GO
