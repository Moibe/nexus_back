-- 0037 · La bitácora de las llamadas a los conectores (NEX-661; Moibe, 2026-12-16: «empieza por hacer la 661»).
--
-- La tarea: «Para dar soporte, ver desde Nexus Monitor qué conectores tiene cada organización y cómo les va», con cuántas llamadas hicieron en los últimos
-- 7 y 30 días y cuántas fallaron. Hasta hoy solo se guardaba cómo salió la ÚLTIMA prueba de cada conector (`connectors.lastTest*`), y lo que consultan los
-- procesos no dejaba nada que contar.
--
--   connectorCalls   UN renglón por llamada a la API de un conector, salga como salga: de qué organización y conector, qué operación, de dónde se pidió
--                    (una prueba, un proceso o la Búsqueda), cómo terminó, con qué código contestó la API y cuánto tardó. NO guarda los parámetros (pueden
--                    ser el RFC o la CURP de una persona), ni la dirección, ni lo que contestó la API, ni la credencial, ni quién la pidió. Es bitácora:
--                    solo se agrega, y solo la lee Nexus Monitor, que no mira más allá de 30 días.
--
-- El conector va copiado (su id y cómo se llamaba) y NO como llave foránea: al borrarlo, sus llamadas se siguen contando. Nada se rellena hacia atrás: se
-- cuenta desde el día en que se aplica esta migración en cada ambiente, y Monitor lo dice mientras no pasen 30 días.

IF OBJECT_ID('nexus.connectors', 'U') IS NULL
    THROW 51037, 'Falta nexus.connectors: la crea la migración 0023.', 1;
GO

CREATE TABLE [nexus].[connectorCalls] (
    [callId] bigint IDENTITY(1,1) NOT NULL,
    [tenant] varchar(63) NOT NULL,
    -- El `publicId` del conector y su nombre cuando se llamó.
    [connectorPublicId] varchar(41) NOT NULL,
    [connectorName] nvarchar(120) NOT NULL,
    -- El id de la operación dentro de la especificación.
    [operation] nvarchar(64) NOT NULL,
    -- prueba («Probar» en Configuración › Conectores), proceso («Consultar API» del motor de reglas: el lienzo y cada ejecución) o busqueda (NEX-659).
    [origin] varchar(10) NOT NULL,
    -- Cómo terminó: ok (la API contestó 2xx), error (contestó otra cosa: el código está en `httpStatus`), sin_respuesta (no se pudo hablar con ella: no
    -- conecta, tarda demasiado, su certificado no vale o su dirección no está permitida), sin_token (OAuth2: no se consiguió el token y a la API ni se le
    -- llamó) o sin_credencial (el servidor no pudo descifrar la credencial guardada).
    [outcome] varchar(20) NOT NULL,
    [httpStatus] int NULL,
    [durationMs] int NULL,
    [createdAt] datetime2(7) NOT NULL CONSTRAINT [DF_connectorCalls_createdAt] DEFAULT (sysutcdatetime()),

    CONSTRAINT [PK_connectorCalls] PRIMARY KEY CLUSTERED ([callId]),
    CONSTRAINT [FK_connectorCalls_tenant] FOREIGN KEY ([tenant]) REFERENCES [nexus].[tenants] ([guid]),
    CONSTRAINT [CK_connectorCalls_connector] CHECK ([connectorPublicId] LIKE 'conector-%' AND len([connectorPublicId]) = (41) AND len(ltrim(rtrim([connectorName]))) > (0)),
    CONSTRAINT [CK_connectorCalls_operation] CHECK (len(ltrim(rtrim([operation]))) > (0)),
    CONSTRAINT [CK_connectorCalls_origin] CHECK ([origin] COLLATE Latin1_General_BIN2 IN ('prueba', 'proceso', 'busqueda')),
    -- Solo si la API contestó hay código y tiempo.
    CONSTRAINT [CK_connectorCalls_outcome] CHECK (
        ([outcome] COLLATE Latin1_General_BIN2 IN ('ok', 'error') AND [httpStatus] IS NOT NULL AND [durationMs] IS NOT NULL AND [durationMs] >= (0))
        OR ([outcome] COLLATE Latin1_General_BIN2 IN ('sin_respuesta', 'sin_token', 'sin_credencial') AND [httpStatus] IS NULL AND [durationMs] IS NULL)
    )
);
GO

-- Monitor suma los últimos 30 días de todas las organizaciones: se responde entero desde este índice.
CREATE NONCLUSTERED INDEX [IX_connectorCalls_createdAt] ON [nexus].[connectorCalls] ([createdAt])
    INCLUDE ([tenant], [connectorPublicId], [connectorName], [origin], [outcome], [httpStatus], [durationMs]);
GO
