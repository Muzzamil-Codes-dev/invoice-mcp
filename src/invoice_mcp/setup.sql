-- The login that the server uses, its rights, and the log. Running it twice changes nothing.
-- A login belongs to the whole Postgres server, but its rights below are for this database.

DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'invoice_assistant') THEN
        CREATE ROLE invoice_assistant;
    END IF;
END $$;


-- First take away everything, because a login that is already there could do more than it should.

ALTER ROLE invoice_assistant LOGIN
    NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
ALTER ROLE invoice_assistant RESET ALL;

-- What it owns goes to the owner first. Otherwise DROP OWNED would delete it, and here it should
-- only take away the rights that were given to the login.
REASSIGN OWNED BY invoice_assistant TO CURRENT_USER;
DROP OWNED BY invoice_assistant;

DO $$
DECLARE
    membership record;
BEGIN
    FOR membership IN
        SELECT roleid::regrole AS role, grantor::regrole AS grantor
        FROM pg_auth_members WHERE member = 'invoice_assistant'::regrole
    LOOP
        EXECUTE format('REVOKE %s FROM invoice_assistant GRANTED BY %s CASCADE',
                       membership.role, membership.grantor);
    END LOOP;
    EXECUTE format('ALTER ROLE invoice_assistant IN DATABASE %I RESET ALL', current_database());
    -- Postgres lets every login make temporary tables. That can only be taken from all of them.
    EXECUTE format('REVOKE TEMPORARY ON DATABASE %I FROM PUBLIC', current_database());
END $$;

-- Before Postgres 15, every login could also add tables here.
REVOKE CREATE ON SCHEMA public FROM PUBLIC;


-- The log. The tables of the invoices belong to invoice-intake, so this has a schema of its own.

CREATE SCHEMA IF NOT EXISTS invoice_mcp;

CREATE TABLE IF NOT EXISTS invoice_mcp.log (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    at          timestamptz NOT NULL DEFAULT now(),
    person_id   text NOT NULL,
    person_name text NOT NULL,
    job         text NOT NULL,
    client      text NOT NULL,
    tool        text NOT NULL,
    result      text NOT NULL CHECK (result IN ('answered', 'refused', 'failed')),
    why         text,
    rows        integer NOT NULL,
    documents   bigint[] NOT NULL,
    invoices    bigint[] NOT NULL,
    took_ms     integer NOT NULL
);


-- Then give it these rights and no others. It cannot choose an id or a time.

GRANT USAGE ON SCHEMA assistant, invoice_mcp TO invoice_assistant;

GRANT SELECT ON
    assistant.carriers,
    assistant.documents,
    assistant.document_lines,
    assistant.document_reasons,
    assistant.invoices,
    assistant.invoice_lines,
    assistant.shipments
TO invoice_assistant;

GRANT INSERT (document_id, action, why, person_id, person_name)
    ON assistant.suggestions TO invoice_assistant;

GRANT INSERT (person_id, person_name, job, client, tool, result, why, rows, documents, invoices,
              took_ms)
    ON invoice_mcp.log TO invoice_assistant;
