-- 0028 · Un cuarto caso del Resultado: «alerta» (NEX-650 «BS-25», Moibe, 2026-12-10: «ahora sigue con BS-25»; reporte de pruebas del 2026-12-07: «El
-- resultado final solo admite tres salidas (sí, no, sin datos); no hay niveles como Alerta»).
--
-- El nodo Resultado del motor de reglas tiene, además de su «Condición», una entrada «Alerta» opcional: si la condición se cumple pero la regla de
-- «Alerta» no (o le faltan datos), el proceso termina con la palabra de ese caso («Alerta», «Aprobada con observaciones»…), no con la de «se cumple».
-- Así una regla que pide atención (RF-15: los ingresos del estado financiero contra los de la declaración, ±5 %) ya no tiene que rechazar.
--
--   outcomeCase   pasa de varchar(3) a varchar(6) y admite `alerta`. Una ejecución con alerta está COMPLETA (se pudo decidir): la restricción
--                 `CK_processRuns_statusOutcome` ya lo dice así (solo `sin` es incompleta), pero se rehace porque nombra la columna.
--
-- Nada de lo guardado cambia: las ejecuciones de antes siguen con si, no o sin.

IF OBJECT_ID('nexus.processRuns', 'U') IS NULL
    THROW 51028, 'Falta nexus.processRuns: la crea la migración 0009.', 1;
GO

ALTER TABLE [nexus].[processRuns] DROP CONSTRAINT [CK_processRuns_statusOutcome];
GO
ALTER TABLE [nexus].[processRuns] DROP CONSTRAINT [CK_processRuns_outcomeCase];
GO

ALTER TABLE [nexus].[processRuns] ALTER COLUMN [outcomeCase] varchar(6) NOT NULL;
GO

ALTER TABLE [nexus].[processRuns] WITH CHECK ADD CONSTRAINT [CK_processRuns_outcomeCase]
    CHECK ([outcomeCase] COLLATE Latin1_General_BIN2 IN ('si', 'no', 'sin', 'alerta'));
GO
ALTER TABLE [nexus].[processRuns] WITH CHECK ADD CONSTRAINT [CK_processRuns_statusOutcome]
    CHECK (([outcomeCase] = 'sin' AND [status] = 'incompleta') OR ([outcomeCase] <> 'sin' AND [status] = 'completa'));
GO

-- Las vistas de la búsqueda (0020, 0021) leen la columna, directo o a través de otra vista: que tomen su largo nuevo. Se refrescan TODAS las del
-- esquema `consulta` en el orden en que se crearon (una vista va después de las que lee).
DECLARE @vista nvarchar(300);
DECLARE vistas CURSOR LOCAL FAST_FORWARD FOR
    SELECT QUOTENAME(SCHEMA_NAME(v.schema_id)) + N'.' + QUOTENAME(v.name)
    FROM sys.views v
    WHERE SCHEMA_NAME(v.schema_id) = N'consulta'
    ORDER BY v.create_date, v.object_id;
OPEN vistas;
FETCH NEXT FROM vistas INTO @vista;
WHILE @@FETCH_STATUS = 0
BEGIN
    EXEC sys.sp_refreshview @vista;
    FETCH NEXT FROM vistas INTO @vista;
END
CLOSE vistas;
DEALLOCATE vistas;
GO
