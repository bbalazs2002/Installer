-- Invitations (one kind, for a new person and for one who already has an account), whether an
-- e-mail address is verified, and what an application may learn about accounts it no longer has.

-- An invitation belongs to an application and an address. It makes no account and no access
-- until it is accepted.
CREATE TABLE invitations (
  token_hash  text PRIMARY KEY,
  client_id   text NOT NULL REFERENCES clients(id) ON DELETE CASCADE,
  email       text NOT NULL,                 -- normalised like users.email
  name        text,                          -- a suggestion for the setup page
  expires_at  timestamptz NOT NULL,
  accepted_at timestamptz,
  revoked_at  timestamptz,
  created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX invitations_by_client ON invitations (client_id, email);

-- An address a maintainer entered counts as verified; one the person changed does not.
ALTER TABLE users ADD COLUMN email_verified_at timestamptz;
UPDATE users SET email_verified_at = created_at;

-- A link that no longer exists, so an application can ask about an account it once had. Only
-- ids, no personal data.
CREATE TABLE gone_links (
  client_id text NOT NULL REFERENCES clients(id) ON DELETE CASCADE,
  user_id   uuid NOT NULL,
  reason    text NOT NULL CHECK (reason IN ('deleted', 'unlinked')),
  at        timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (client_id, user_id)
);
