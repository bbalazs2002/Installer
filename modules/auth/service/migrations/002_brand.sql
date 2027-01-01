-- The look of an application's sign-in pages (its own style sheet and files), the addresses an
-- application may send people to after a sign-out, and the application an invite belongs to.

ALTER TABLE clients ADD COLUMN brand jsonb NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE clients ADD COLUMN logout_redirect_uris text[] NOT NULL DEFAULT '{}';

CREATE TABLE brand_files (
  client_id    text NOT NULL REFERENCES clients(id) ON DELETE CASCADE,
  path         text NOT NULL,
  content_type text NOT NULL,
  body         bytea NOT NULL,
  sha256       text NOT NULL,
  PRIMARY KEY (client_id, path)
);

ALTER TABLE setup_tokens ADD COLUMN client_id text REFERENCES clients(id) ON DELETE SET NULL;
