-- 0029 · «Está bien» por campo y «Reabrir» un documento revisado (HU 3 de HITL, NEX-620; Moibe, 2026-12-14: «si dale»).
--
-- Hasta aquí un campo que pedía revisión solo se resolvía CORRIGIÉNDOLO (`fieldCorrections`, 0007), y el documento entero se daba por revisado
-- con «Marcar como verificado» (`documentVerifications`, 0027). La historia pide dos cosas más:
--
--   «Dado un valor correcto, cuando elijo “Está bien”, entonces el campo queda revisado.»
--       → `fieldConfirmations`: una persona dice que lo que leyó la extracción (o lo que ya se había corregido) es correcto, sin cambiarlo. Es de
--         SOLO AGREGAR, como las correcciones, y NO es una corrección: el valor vigente no cambia (HU 8: «confirmar sin cambios no cuenta como
--         corrección»). `valueConfirmed` es el valor que tenía el campo cuando se confirmó, para la historia. Va pegada al DATO (`factId`): si el
--         documento se vuelve a extraer, lo nuevo se revisa otra vez (a diferencia de las correcciones, que se trasladan: NEX-614).
--
--   «Dado un documento Revisado, cuando elijo “Reabrir”, entonces vuelve a En duda y conserva el historial de lo anterior.»
--       → `documentVerifications.eventKind`: la tabla de la 0027 pasa a ser la línea de tiempo de la revisión del documento. `verifica` es lo que
--         había (todo lo guardado se queda así); `reabre` es un renglón nuevo, de quien reabrió y cuándo (`verifiedBy`, `verifiedAt`), sin
--         `requested` ni `pendingFields` (van en 0). Nada se borra: la verificación de antes sigue ahí, con sus correcciones y confirmaciones. Al
--         leer (`servicios/datos_extraidos`), el último renglón de la extracción vigente manda: tras un `reabre`, lo que se corrigió o confirmó
--         ANTES deja de contar como revisado y el documento vuelve a pedir revisión de esos campos (los valores corregidos se quedan: son datos).
--
-- El estado que enseña la pantalla se sigue calculando al leer; no se guarda.

IF OBJECT_ID('nexus.documentVerifications', 'U') IS NULL
    THROW 51029, 'Falta nexus.documentVerifications: la crea la migración 0027.', 1;
GO

CREATE TABLE [nexus].[fieldConfirmations] (
    [confirmationId] bigint IDENTITY(1,1) NOT NULL,
    [factId] bigint NOT NULL,
    [valueConfirmed] nvarchar(MAX) NULL,
    [confirmedAt] datetime2(7) NOT NULL CONSTRAINT [DF_fieldConfirmations_confirmedAt] DEFAULT (sysutcdatetime()),
    [confirmedBy] varchar(254) NOT NULL,

    CONSTRAINT [PK_fieldConfirmations] PRIMARY KEY CLUSTERED ([confirmationId]),
    -- Igual que las correcciones: borrar el dato (su corrida, su documento) se las lleva.
    CONSTRAINT [FK_fieldConfirmations_fact] FOREIGN KEY ([factId]) REFERENCES [nexus].[entityFacts] ([factId]) ON DELETE CASCADE
);
GO

-- La última confirmación de un campo es la que cuenta.
CREATE NONCLUSTERED INDEX [IX_fieldConfirmations_fact] ON [nexus].[fieldConfirmations] ([factId], [confirmationId]);
GO

-- Todo lo guardado hasta hoy fue «verificar». WITH VALUES no hace falta con NOT NULL + DEFAULT: SQL Server rellena los renglones existentes.
ALTER TABLE [nexus].[documentVerifications]
    ADD [eventKind] varchar(8) NOT NULL CONSTRAINT [DF_documentVerifications_eventKind] DEFAULT ('verifica');
GO

-- Comparado en binario: con la intercalación CI de las bases de CSI, `IN ('verifica', 'reabre')` dejaría pasar «VERIFICA» (ver la 0002).
ALTER TABLE [nexus].[documentVerifications] WITH CHECK ADD CONSTRAINT [CK_documentVerifications_eventKind]
    CHECK ([eventKind] COLLATE Latin1_General_BIN2 IN ('verifica', 'reabre'));
GO

-- Reabrir no pide ni cuenta nada: eso es de la verificación.
ALTER TABLE [nexus].[documentVerifications] WITH CHECK ADD CONSTRAINT [CK_documentVerifications_reopen]
    CHECK ([eventKind] = 'verifica' OR ([requested] = (0) AND [pendingFields] = (0)));
GO
