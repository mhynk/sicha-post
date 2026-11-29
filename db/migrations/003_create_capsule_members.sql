CREATE TABLE capsule_members (
    id                 BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    capsule_id         BIGINT NOT NULL REFERENCES capsules(id),
    user_id            BIGINT NOT NULL REFERENCES users(id),
    timezone           TEXT NOT NULL,
    unlock_at_utc      TIMESTAMPTZ NOT NULL,
    access_token_hash  TEXT NOT NULL UNIQUE,
    opened_at          TIMESTAMPTZ,
    joined_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (capsule_id, user_id)
);