-- 0030 · Documentos DESCARTADOS de un expediente (HU 4 de HITL, NEX-621; Moibe, 2026-12-14: «si, adelante»).
--
-- Hasta aquí sacar un documento de un expediente («Quitar», 2026-11-04) borraba su renglón de `caseDocuments` y solo quedaba la anotación en la
-- bitácora. La historia pide:
--
--   «Dado que descarto un documento después de confirmar en un aviso, entonces sale del expediente y queda como “Descartado”, con registro de quién
--    decidió y cuándo.»
--   «Dado un tipo configurado como único con dos documentos en el expediente, […] el usuario elige cuál se usa y el otro queda excluido, con registro
--    de quién decidió.»
--
-- `caseDocumentDiscards`: cada vez que un documento SALE de un expediente queda aquí un renglón, con quién, cuándo y por qué:
--   - `manual`        alguien lo descartó («Descartar»; también el DELETE de la API, que antes solo lo sacaba);
--   - `otro_elegido`  había dos o más del mismo tipo documental y alguien eligió OTRO (`inFavorOfDocumentId`) como el que se usa;
--   - `reemplazado`   alguien subió otro archivo en su lugar (`inFavorOfDocumentId` es el nuevo).
-- El renglón de `caseDocuments` se sigue BORRANDO: así un descartado deja de contar en todo lo que ya lee la pertenencia (el total del expediente, los
-- procesos, el tipo repetido, las vistas de la Búsqueda y el índice semántico) sin tocar ninguna de esas consultas. «Devolver al expediente» vuelve a
-- meterlo (con su `addedAt`/`addedBy` de antes, que se guardan aquí) y cierra el descarte (`restoredAt`, `restoredBy`). Nada se borra: un documento que
-- se descarta, se devuelve y se vuelve a descartar deja dos renglones.
--
-- Un descarte abierto (sin `restoredAt`) por documento y expediente, a lo más: lo cuida el índice único filtrado. Si el documento vuelve a entrar al
-- expediente por otro camino (subirlo otra vez, meterlo por la API), su descarte abierto se cierra en la misma transacción.

IF OBJECT_ID('nexus.caseDocuments', 'U') IS NULL
    THROW 51030, 'Falta nexus.caseDocuments: la crea la migración 0003.', 1;
GO

CREATE TABLE [nexus].[caseDocumentDiscards] (
    [discardId] bigint IDENTITY(1,1) NOT NULL,
    [caseId] bigint NOT NULL,
    [documentId] bigint NOT NULL,
    [discardKind] varchar(12) NOT NULL,
    [reason] nvarchar(500) NULL,
    [inFavorOfDocumentId] bigint NULL,
    [discardedAt] datetime2(7) NOT NULL CONSTRAINT [DF_caseDocumentDiscards_discardedAt] DEFAULT (sysutcdatetime()),
    [discardedBy] varchar(254) NOT NULL,
    -- Cuándo y quién lo había metido al expediente: «Devolver» lo restituye tal cual.
    [originalAddedAt] datetime2(7) NOT NULL,
    [originalAddedBy] varchar(254) NOT NULL,
    [restoredAt] datetime2(7) NULL,
    [restoredBy] varchar(254) NULL,

    CONSTRAINT [PK_caseDocumentDiscards] PRIMARY KEY CLUSTERED ([discardId]),
    -- Borrar el expediente se lleva sus descartes, como se lleva su pertenencia.
    CONSTRAINT [FK_caseDocumentDiscards_case] FOREIGN KEY ([caseId]) REFERENCES [nexus].[cases] ([caseId]) ON DELETE CASCADE,
    CONSTRAINT [FK_caseDocumentDiscards_document] FOREIGN KEY ([documentId]) REFERENCES [nexus].[documents] ([documentId]),
    CONSTRAINT [FK_caseDocumentDiscards_inFavorOf] FOREIGN KEY ([inFavorOfDocumentId]) REFERENCES [nexus].[documents] ([documentId]),
    -- En binario: con la intercalación CI de las bases de CSI, un IN dejaría pasar «MANUAL» (ver la 0002).
    CONSTRAINT [CK_caseDocumentDiscards_kind] CHECK ([discardKind] COLLATE Latin1_General_BIN2 IN ('manual', 'otro_elegido', 'reemplazado')),
    -- Elegir otro o reemplazar dicen a favor de cuál; descartar a mano no.
    CONSTRAINT [CK_caseDocumentDiscards_inFavorOf] CHECK (
        ([discardKind] = 'manual' AND [inFavorOfDocumentId] IS NULL)
        OR ([discardKind] <> 'manual' AND [inFavorOfDocumentId] IS NOT NULL AND [inFavorOfDocumentId] <> [documentId])
    ),
    -- Devuelto: con quién y cuándo, los dos o ninguno.
    CONSTRAINT [CK_caseDocumentDiscards_restored] CHECK (([restoredAt] IS NULL AND [restoredBy] IS NULL) OR ([restoredAt] IS NOT NULL AND [restoredBy] IS NOT NULL))
);
GO

-- A lo más un descarte abierto por documento en un expediente.
CREATE UNIQUE NONCLUSTERED INDEX [UQ_caseDocumentDiscards_open] ON [nexus].[caseDocumentDiscards] ([caseId], [documentId]) WHERE [restoredAt] IS NULL;
GO

CREATE NONCLUSTERED INDEX [IX_caseDocumentDiscards_document] ON [nexus].[caseDocumentDiscards] ([documentId]) INCLUDE ([caseId]);
GO
