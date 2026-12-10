-- 복합 외래키 (capsule_id, id) 로 참조할 수 있도록 UNIQUE 추가
ALTER TABLE capsule_members ADD UNIQUE (capsule_id, id);

CREATE TABLE letters (
    id                BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    capsule_id        BIGINT NOT NULL REFERENCES capsules(id),
    author_member_id  BIGINT NOT NULL,
    to_member_id      BIGINT,                 -- NULL = 모두에게
    body              TEXT NOT NULL,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),

    -- 쓴 사람과 받는 사람 모두 같은 캡슐의 멤버여야 함
    FOREIGN KEY (capsule_id, author_member_id)
        REFERENCES capsule_members (capsule_id, id),
    FOREIGN KEY (capsule_id, to_member_id)
        REFERENCES capsule_members (capsule_id, id),

    -- 빈 편지 금지 (공백만 있는 것도)
    CHECK (length(trim(body)) > 0)
);
