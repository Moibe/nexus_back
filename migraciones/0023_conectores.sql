-- 0023 · Los conectores: APIs de terceros que una organización da de alta con su especificación OpenAPI (Moibe, 2026-12-04: «trabajaremos la
-- sección llamada Conectores. Quiero ahí poder recibir especificaciones openapi para recibir la info de apis de 3eros, algo parecido a la
-- integración que hice en buzzword-agentes-ui»).
--
--   connectors   UNA fila por conector de una organización: su nombre, a qué URL base se le pega, la especificación tal como se recibió (JSON o
--                YAML; OpenAPI 3.x o Swagger 2), las operaciones de LECTURA (GET) que la organización eligió exponer —ya analizadas: ruta,
--                parámetros con su tipo, dónde viajan, si son obligatorios, ejemplos—, cómo se autentica y, si hace falta, su credencial CIFRADA
--                (Fernet, con la misma llave del servidor que cifra los secrets de los webhooks; nunca en claro). Guarda también cómo salió la
--                última prueba, para enseñarlo en el listado.
--
-- Nace directo en SQL (decisión del 2026-10-28) y arranca vacía. No toca el esquema [consulta]: la búsqueda no la ve, y no hace falta nada del
-- DBA. Borrar un conector borra su fila (no hay nada que lo referencie todavía).

IF SCHEMA_ID('nexus') IS NULL
    THROW 51001, 'Falta el esquema nexus: lo crea el DBA (usrNexusDDL no puede crear esquemas).', 1;
GO

CREATE TABLE [nexus].[connectors] (
    [connectorId] bigint IDENTITY(1,1) NOT NULL,
    -- `conector-` + 32 hexadecimales.
    [publicId] varchar(41) NOT NULL,
    [tenant] varchar(63) NOT NULL,
    [name] nvarchar(120) NOT NULL,
    [description] nvarchar(500) NULL,
    -- A dónde se le pega: https://… (lo de la especificación o lo que escribió quien lo dio de alta), sin la diagonal del final.
    [baseUrl] nvarchar(500) NOT NULL,
    -- La especificación tal como llegó (hasta 3 MB) y su `info.title`.
    [specText] nvarchar(MAX) NOT NULL,
    [specTitle] nvarchar(200) NULL,
    -- Las operaciones expuestas, ya analizadas: `[{id, metodo, ruta, resumen, descripcion, parametros: [...]}]`.
    [operationsJson] nvarchar(MAX) NOT NULL,
    -- none · header (una cabecera, p. ej. X-API-Key o Authorization) · query (un parámetro) · basic (usuario y contraseña).
    [authType] varchar(10) NOT NULL CONSTRAINT [DF_connectors_authType] DEFAULT ('none'),
    -- El nombre de la cabecera o del parámetro, o el usuario en basic.
    [authName] nvarchar(200) NULL,
    -- La credencial cifrada con Fernet. NUNCA sale del servidor: el front solo sabe si hay una.
    [authSecretEncrypted] nvarchar(4000) NULL,
    [createdBy] varchar(63) NOT NULL,
    [createdAt] datetime2(7) NOT NULL CONSTRAINT [DF_connectors_createdAt] DEFAULT (sysutcdatetime()),
    [updatedBy] varchar(63) NOT NULL,
    [updatedAt] datetime2(7) NOT NULL CONSTRAINT [DF_connectors_updatedAt] DEFAULT (sysutcdatetime()),
    -- La última prueba («Probar» una operación): cuándo, si respondió 2xx y con qué código (NULL si no se llegó a hablar con la API).
    [lastTestAt] datetime2(7) NULL,
    [lastTestOk] bit NULL,
    [lastTestStatus] int NULL,

    CONSTRAINT [PK_connectors] PRIMARY KEY CLUSTERED ([connectorId]),
    CONSTRAINT [UQ_connectors_publicId] UNIQUE NONCLUSTERED ([publicId]),
    -- Dos conectores de una organización no se llaman igual.
    CONSTRAINT [UQ_connectors_name] UNIQUE NONCLUSTERED ([tenant], [name]),
    CONSTRAINT [FK_connectors_tenant] FOREIGN KEY ([tenant]) REFERENCES [nexus].[tenants] ([guid]),
    CONSTRAINT [CK_connectors_publicId] CHECK ([publicId] LIKE 'conector-%' AND [publicId] COLLATE Latin1_General_BIN2 = lower([publicId]) AND len([publicId]) = (41) AND NOT substring([publicId], 10, 32) LIKE '%[^0-9a-f]%'),
    CONSTRAINT [CK_connectors_tenant] CHECK (len(ltrim(rtrim([tenant]))) > (0) AND [tenant] COLLATE Latin1_General_BIN2 = lower([tenant]) AND NOT [tenant] LIKE '% %'),
    CONSTRAINT [CK_connectors_name] CHECK (len(ltrim(rtrim([name]))) > (0)),
    CONSTRAINT [CK_connectors_baseUrl] CHECK ([baseUrl] LIKE 'http%://%'),
    CONSTRAINT [CK_connectors_spec] CHECK (len(ltrim(rtrim([specText]))) > (0)),
    CONSTRAINT [CK_connectors_operations] CHECK (isjson([operationsJson]) = (1)),
    CONSTRAINT [CK_connectors_authType] CHECK ([authType] IN ('none', 'header', 'query', 'basic')),
    -- Sin autenticación no hay nombre ni credencial; con ella, hay nombre.
    CONSTRAINT [CK_connectors_auth] CHECK (
        ([authType] = 'none' AND [authName] IS NULL AND [authSecretEncrypted] IS NULL)
        OR ([authType] <> 'none' AND [authName] IS NOT NULL AND len(ltrim(rtrim([authName]))) > (0))
    )
);
GO
