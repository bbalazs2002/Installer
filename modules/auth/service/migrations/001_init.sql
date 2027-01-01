-- The data model of the auth service (spec section 8). Every token and code is random, at least
-- 256 bits, and only its SHA-256 is stored.

CREATE TABLE users (
  id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  email       text NOT NULL UNIQUE,            -- NFKC-normalised, lower case
  name        text NOT NULL,
  is_admin    boolean NOT NULL DEFAULT false,
  disabled_at timestamptz,
  locked_at   timestamptz,                     -- the strict account lock: stays until unlocked
  created_at  timestamptz NOT NULL DEFAULT now()
);

-- provider 'password': subject is the user's id, secret_hash an argon2id hash.
-- Later providers (an external profile) use the same table.
CREATE TABLE identities (
  user_id     uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  provider    text NOT NULL,
  subject     text NOT NULL,
  secret_hash text,
  created_at  timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (user_id, provider),
  UNIQUE (provider, subject)
);

CREATE TABLE totp (
  user_id    uuid PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
  secret_enc text NOT NULL,                    -- AES-256-GCM, "<key id>.<iv>.<tag>.<data>"
  last_step  bigint NOT NULL DEFAULT 0,        -- replay protection
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE recovery_codes (
  user_id   uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  code_hash text NOT NULL,
  used_at   timestamptz,
  PRIMARY KEY (user_id, code_hash)
);

CREATE TABLE setup_tokens (
  token_hash     text PRIMARY KEY,
  user_id        uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  purpose        text NOT NULL CHECK (purpose IN ('invite', 'reset')),
  reset_password boolean NOT NULL DEFAULT true,
  reset_totp     boolean NOT NULL DEFAULT true,
  expires_at     timestamptz NOT NULL,
  used_at        timestamptz,
  created_at     timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE clients (
  id           text PRIMARY KEY,
  display_name text NOT NULL,
  secret_hash  text NOT NULL,
  redirect_uris text[] NOT NULL,
  access       text NOT NULL CHECK (access IN ('all', 'listed')),
  source       text NOT NULL,                  -- 'external' or 'managed:<app>'
  disabled_at  timestamptz,
  failed_count integer NOT NULL DEFAULT 0,     -- wrong secrets since the last good one
  locked_until timestamptz,
  created_at   timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE client_access (
  client_id text NOT NULL REFERENCES clients(id) ON DELETE CASCADE,
  user_id   uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  PRIMARY KEY (client_id, user_id)
);

CREATE TABLE device_sessions (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  token_hash    text NOT NULL UNIQUE,
  user_id       uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  ip            text,
  user_agent    text,
  created_at    timestamptz NOT NULL DEFAULT now(),
  last_seen_at  timestamptz NOT NULL DEFAULT now(),
  expires_at    timestamptz NOT NULL,          -- the idle limit; the absolute one is created_at + max
  revoked_at    timestamptz,
  revoke_reason text
);

CREATE TABLE links (
  user_id      uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  client_id    text NOT NULL REFERENCES clients(id) ON DELETE CASCADE,
  created_at   timestamptz NOT NULL DEFAULT now(),
  last_used_at timestamptz,
  PRIMARY KEY (user_id, client_id)
);

CREATE TABLE auth_codes (
  code_hash         text PRIMARY KEY,
  client_id         text NOT NULL,
  device_session_id uuid NOT NULL,
  user_id           uuid NOT NULL,
  redirect_uri      text NOT NULL,
  code_challenge    text NOT NULL,
  expires_at        timestamptz NOT NULL,
  used_at           timestamptz,
  sid_hash          text                       -- the session made from this code
);

-- No foreign keys: a session outlives what it points to, so that the answer can say why it
-- ended (user_deleted, unlinked ...). Old ended sessions are cleaned up hourly.
CREATE TABLE app_sessions (
  sid_hash          text PRIMARY KEY,
  client_id         text NOT NULL,
  device_session_id uuid NOT NULL,
  user_id           uuid NOT NULL,
  created_at        timestamptz NOT NULL DEFAULT now(),
  last_check_at     timestamptz NOT NULL DEFAULT now(),
  revoked_at        timestamptz,
  revoke_reason     text
);
CREATE INDEX app_sessions_device ON app_sessions (device_session_id);
CREATE INDEX app_sessions_user_client ON app_sessions (user_id, client_id);

CREATE TABLE login_attempts (
  id      bigserial PRIMARY KEY,
  ip      text,
  user_id uuid,
  at      timestamptz NOT NULL DEFAULT now(),
  ok      boolean NOT NULL,
  stage   text NOT NULL                        -- 'check' (the pre-check) or 'login'
);
CREATE INDEX login_attempts_user ON login_attempts (user_id, at);
CREATE INDEX login_attempts_ip ON login_attempts (ip, at);

CREATE TABLE events (
  id        bigserial PRIMARY KEY,
  user_id   uuid,
  type      text NOT NULL,
  client_id text,
  ip        text,
  at        timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX events_user ON events (user_id, at DESC);
