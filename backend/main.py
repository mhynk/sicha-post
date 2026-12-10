import hashlib
import os
import secrets
from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import psycopg
from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field, field_validator

load_dotenv()
DATABASE_URL = os.environ["DATABASE_URL"]
ALLOWED_ORIGINS = os.environ.get("ALLOWED_ORIGINS", "http://localhost:5173").split(",")

app = FastAPI()
app.add_middleware(
    CORSMiddleware,
    allow_origins= ALLOWED_ORIGINS,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health")
def health():
    with psycopg.connect(DATABASE_URL) as conn:
        db_time = conn.execute("SELECT now()").fetchone()[0]
    return {"status": "ok", "db_time": db_time.isoformat()}


# ---------- 토큰 ----------

def new_token() -> str:
    # 32바이트 무작위 값 → URL에 넣어도 안전한 문자열 (약 43자)
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    # DB에는 개인 토큰 원문 대신 이 해시만 저장한다.
    return hashlib.sha256(token.encode()).hexdigest()


# ---------- 요청 형식 (pydantic) ----------

class CreatorIn(BaseModel):
    name: str = Field(min_length=1, max_length=50)
    email: str = Field(min_length=3, max_length=254)
    timezone: str  # IANA 이름, 예: Asia/Seoul

    @field_validator("name")
    @classmethod
    def strip_name(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("이름을 입력해 주세요")
        return v

    @field_validator("email")
    @classmethod
    def normalize_email(cls, v: str) -> str:
        v = v.strip().lower()
        local, _, domain = v.partition("@")
        if not local or "." not in domain:
            raise ValueError("이메일 형식이 아니에요")
        return v

    @field_validator("timezone")
    @classmethod
    def check_timezone(cls, v: str) -> str:
        try:
            ZoneInfo(v)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError(f"알 수 없는 시간대예요: {v}")
        return v


class CapsuleCreate(BaseModel):
    title: str = Field(min_length=1, max_length=100)
    # 벽시계 시각 (시간대 없음). 기본값: 2027년 1월 1일 0시
    unlock_local: datetime = datetime(2027, 1, 1, 0, 0)
    creator: CreatorIn

    @field_validator("unlock_local")
    @classmethod
    def must_be_wall_clock(cls, v: datetime) -> datetime:
        if v.tzinfo is not None:
            raise ValueError("unlock_local에는 시간대를 붙이지 마세요 (예: 2027-01-01T00:00:00)")
        return v


# ---------- API ----------

@app.post("/capsules", status_code=201)
def create_capsule(body: CapsuleCreate):
    creator = body.creator
    invite_token = new_token()
    member_token = new_token()

    # with 블록 안의 쿼리는 모두 한 트랜잭션.
    # 정상 종료 → COMMIT, 중간에 예외 → ROLLBACK (캡슐만 생기고 멤버는 없는 상태 방지)
    with psycopg.connect(DATABASE_URL) as conn:
        # 1) 만든 사람: 이메일이 이미 있으면 기존 사용자 사용 (이름은 덮어쓰지 않음)
        #    DO NOTHING은 RETURNING으로 아무것도 안 돌려주기 때문에,
        #    값이 바뀌지 않는 UPDATE를 해서 기존 행의 id를 받아온다.
        user_id = conn.execute(
            """
            INSERT INTO users (email, name)
            VALUES (%s, %s)
            ON CONFLICT (email) DO UPDATE SET email = EXCLUDED.email
            RETURNING id
            """,
            (creator.email, creator.name),
        ).fetchone()[0]

        # 2) 캡슐
        capsule_id = conn.execute(
            """
            INSERT INTO capsules (title, owner_id, unlock_local, invite_token)
            VALUES (%s, %s, %s, %s)
            RETURNING id
            """,
            (body.title.strip(), user_id, body.unlock_local, invite_token),
        ).fetchone()[0]

        # 3) 만든 사람을 첫 멤버로.
        #    unlock_local(벽시계) AT TIME ZONE '그 사람 시간대' → 실제 개봉 순간(UTC)
        unlock_at_utc = conn.execute(
            """
            INSERT INTO capsule_members
                (capsule_id, user_id, timezone, unlock_at_utc, access_token_hash)
            SELECT id, %s, %s, unlock_local AT TIME ZONE %s, %s
            FROM capsules
            WHERE id = %s
            RETURNING unlock_at_utc
            """,
            (user_id, creator.timezone, creator.timezone, hash_token(member_token), capsule_id),
        ).fetchone()[0]

    return {
        "capsule_id": capsule_id,
        "invite_token": invite_token,   # 친구들에게 공유: /invite/<invite_token>
        "member_token": member_token,   # 만든 사람 전용: /m/<member_token> (다시 볼 수 없음!)
        # DB 세션 시간대와 상관없이 항상 UTC로 응답 (예: 2026-12-31T15:00:00+00:00)
        "unlock_at_utc": unlock_at_utc.astimezone(timezone.utc).isoformat(),
    }
