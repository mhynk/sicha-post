CREATE TABLE capsules (
    id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    title         TEXT NOT NULL,
    owner_id      BIGINT NOT NULL REFERENCES users(id),
    unlock_local  TIMESTAMP NOT NULL,
    invite_token  TEXT NOT NULL UNIQUE,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);