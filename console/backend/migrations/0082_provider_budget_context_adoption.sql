-- Exact rooted configuration continuation; no allowance or extension rewrite.
CREATE TABLE draft_provider_budget.extension_context_adoptions (
 namespace text NOT NULL, security_domain text NOT NULL, ledger_id text NOT NULL,
 extension_id text NOT NULL, command_id text NOT NULL,
 subject_id text NOT NULL, authorization_digest text NOT NULL,
 configuration_digest text NOT NULL,
 record jsonb NOT NULL, digest text NOT NULL CHECK (digest ~ '^[a-f0-9]{64}$'),
 prepared_at timestamptz NOT NULL, expires_at timestamptz NOT NULL,
 PRIMARY KEY(namespace,security_domain,ledger_id,command_id),
 UNIQUE(namespace,security_domain,ledger_id,extension_id,subject_id,authorization_digest,configuration_digest),
 FOREIGN KEY(namespace,security_domain,ledger_id,extension_id)
 REFERENCES draft_provider_budget.extensions(namespace,security_domain,ledger_id,extension_id),
 CHECK(expires_at > prepared_at)
);
CREATE TRIGGER immutable_extension_context_adoption
 BEFORE UPDATE OR DELETE ON draft_provider_budget.extension_context_adoptions
 FOR EACH ROW EXECUTE FUNCTION draft_provider_budget.reject_extension_rewrite();
