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
    NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS
    CONNECTION LIMIT -1 VALID UNTIL 'infinity';
ALTER ROLE invoice_assistant RESET ALL;

-- Takes back every right that was given to it. It deletes nothing: setup.py stops earlier if the
-- login owns anything here.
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


-- What everyone may do, the login may do too. So nobody but the owner keeps any right here.
-- Postgres itself gives everyone the right to call every function.

REVOKE ALL ON SCHEMA public, assistant, invoice_mcp FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA public, assistant, invoice_mcp FROM PUBLIC;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA public, assistant, invoice_mcp FROM PUBLIC;
REVOKE ALL ON ALL ROUTINES IN SCHEMA public, assistant, invoice_mcp FROM PUBLIC;


-- Large objects are files inside Postgres. With one of those the login would own something.
REVOKE ALL ON FUNCTION lo_create, lo_creat, lo_from_bytea FROM PUBLIC;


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

-- The views call these as the login. None of them reads a table.
GRANT EXECUTE ON FUNCTION
    assistant.may_see,
    assistant.may_see_prices,
    assistant.may_see_all_prices,
    assistant.price,
    assistant.amounts_hold_account,
    assistant.plain,
    assistant.fits_an_amount,
    assistant.with_zeros,
    assistant.holds_known_account,
    assistant.holds_account,
    assistant.is_account,
    assistant.masked,
    assistant.carrier_text
TO invoice_assistant;

GRANT INSERT (document_id, action, why, person_id, person_name)
    ON assistant.suggestions TO invoice_assistant;

GRANT INSERT (person_id, person_name, job, client, tool, result, why, rows, documents, invoices,
              took_ms)
    ON invoice_mcp.log TO invoice_assistant;
