-- 0024 · La búsqueda en lenguaje natural: comparaciones que no distinguen acentos, y un archivo idéntico se cuenta UNA vez (NEX-626 «BS-01», NEX-627
-- «BS-02», NEX-628 «BS-03», 2026-12-04; Moibe: «adelante»).
--
-- BS-01: «¿Cuál es el número de empleado de María Fernanda López Ruiz?» contestaba «No hay información» aunque el dato existía, porque la base es CI_AS
-- (no distingue mayúsculas pero SÍ acentos) y el dato se extrajo como «Maria Fernanda Lopez Ruiz» (y, sin acento, el modelo volvía a escribirlo con él).
-- Aquí las columnas de texto por las que se pregunta salen con `COLLATE Latin1_General_CI_AI`: cualquier `=`, `LIKE` o `IN` contra ellas deja de
-- distinguir acentos Y mayúsculas, sin que el modelo tenga que acordarse de nada (la intercalación de la columna manda sobre la del literal).
--
-- BS-02 y BS-03: un mismo archivo subido a dos expedientes son DOS renglones en `documents` (comparten bytes, `sha256`), y las sumas y las listas lo
-- contaban dos veces («asistió 24 sesiones» cuando eran 12; una persona dos veces en la lista). Y como el criterio del nombre cambiaba con la
-- redacción, la misma pregunta daba 24 o 12. Ahora, de los documentos con los mismos bytes en la organización, las dos vistas dejan UNO (el más
-- antiguo DENTRO de lo que se está mirando: si se pregunta desde un expediente, el de ese expediente) y una columna nueva, `copias`, dice cuántas veces
-- se subió el archivo en lo que se mira (1 = una sola vez). Los reportes de periodos distintos NO se confunden: no tienen los mismos bytes.
--
-- Mismas columnas que la 0020 (más `copias` al final) y mismo aislamiento: `SESSION_CONTEXT(N'organizacion')` y, desde un expediente,
-- `SESSION_CONTEXT(N'expediente')`. Solo se redefinen las dos vistas de datos extraídos; las de expedientes, ejecuciones y correcciones no cambian.
--
-- Como la 0017 y la 0020, se detiene si la base no tiene el esquema [consulta] (51016): ⚠ staging y producción todavía no lo tienen (NEX-615).

IF SCHEMA_ID('consulta') IS NULL
    THROW 51016, 'Falta el esquema consulta: lo crea el DBA (CREATE SCHEMA consulta AUTHORIZATION nexusOwner). Ver docs/solicitudes-dba.md §8.', 1;
GO

IF HAS_PERMS_BY_NAME(N'consulta', N'SCHEMA', N'ALTER') = 0
    THROW 51018, 'usrNexusDDL no tiene ALTER sobre el esquema consulta: falta GRANT ALTER ON SCHEMA::consulta TO usrNexusDDL. Ver docs/solicitudes-dba.md §8.', 1;
GO

IF (SELECT principal_id FROM sys.schemas WHERE name = N'consulta') <> (SELECT principal_id FROM sys.schemas WHERE name = N'nexus')
    THROW 51017, 'El esquema consulta no es del mismo dueño que nexus (nexusOwner): el encadenamiento de propiedad no funcionaría. Ver docs/solicitudes-dba.md §8.', 1;
GO

CREATE OR ALTER VIEW [consulta].[vDocumentoExtraido]
AS
SELECT
    v.documento,
    v.organizacionGuid,
    v.organizacion COLLATE Latin1_General_CI_AI AS organizacion,
    v.archivo COLLATE Latin1_General_CI_AI AS archivo,
    v.mime,
    v.canal,
    v.recibidoEn,
    v.extraccion,
    v.tipoDocumentalId,
    v.tipoDocumental COLLATE Latin1_General_CI_AI AS tipoDocumental,
    v.revisionTipoDocumental,
    v.estado,
    v.confianzaPromedio,
    v.confianzaMinima,
    v.paginas,
    v.extraidoEn,
    v.extracciones,
    v.campos,
    v.camposConValor,
    v.camposFaltantes,
    v.camposCorregidos,
    e.copias
FROM [nexus].[vDocumentoExtraido] v
JOIN [nexus].[documents] d ON d.publicId = v.documento
CROSS APPLY (
    -- Los documentos de la organización con los MISMOS bytes que están a la vista (todos; o, desde un expediente, los que están en él).
    SELECT count(*) AS copias, min(d2.documentId) AS primero
    FROM [nexus].[documents] d2
    WHERE d2.tenant = d.tenant AND d2.sha256 = d.sha256
      AND (
          SESSION_CONTEXT(N'expediente') IS NULL
          OR EXISTS (
              SELECT 1
              FROM [nexus].[cases] c
              JOIN [nexus].[caseDocuments] cd ON cd.caseId = c.caseId
              WHERE c.publicId = CAST(SESSION_CONTEXT(N'expediente') AS varchar(63)) AND c.tenant = d2.tenant AND cd.documentId = d2.documentId
          )
      )
) e
WHERE v.organizacionGuid = CAST(SESSION_CONTEXT(N'organizacion') AS varchar(63))
  AND d.documentId = e.primero;
GO

CREATE OR ALTER VIEW [consulta].[vDatoExtraido]
AS
SELECT
    v.documento,
    v.organizacionGuid,
    v.organizacion COLLATE Latin1_General_CI_AI AS organizacion,
    v.archivo COLLATE Latin1_General_CI_AI AS archivo,
    v.tipoDocumentalId,
    v.tipoDocumental COLLATE Latin1_General_CI_AI AS tipoDocumental,
    v.campo COLLATE Latin1_General_CI_AI AS campo,
    v.nombreCampo COLLATE Latin1_General_CI_AI AS nombreCampo,
    v.fila,
    v.valor COLLATE Latin1_General_CI_AI AS valor,
    v.valorNumero,
    v.valorFecha,
    v.confianza,
    v.pagina,
    v.corregido,
    v.motivoSinValor,
    v.extraidoEn,
    e.copias
FROM [nexus].[vDatoExtraido] v
JOIN [nexus].[documents] d ON d.publicId = v.documento
CROSS APPLY (
    SELECT count(*) AS copias, min(d2.documentId) AS primero
    FROM [nexus].[documents] d2
    WHERE d2.tenant = d.tenant AND d2.sha256 = d.sha256
      AND (
          SESSION_CONTEXT(N'expediente') IS NULL
          OR EXISTS (
              SELECT 1
              FROM [nexus].[cases] c
              JOIN [nexus].[caseDocuments] cd ON cd.caseId = c.caseId
              WHERE c.publicId = CAST(SESSION_CONTEXT(N'expediente') AS varchar(63)) AND c.tenant = d2.tenant AND cd.documentId = d2.documentId
          )
      )
) e
WHERE v.organizacionGuid = CAST(SESSION_CONTEXT(N'organizacion') AS varchar(63))
  AND d.documentId = e.primero;
GO
