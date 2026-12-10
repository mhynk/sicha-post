import hashlib
import os
import secrets
from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import psycopg
from psycopg.rows import dict_row
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field, field_validator, model_validator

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

class PersonIn(BaseModel):
    """캡슐을 만드는 사람, 참여하는 사람 모두 같은 형식."""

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
    creator: PersonIn

    @field_validator("unlock_local")
    @classmethod
    def must_be_wall_clock(cls, v: datetime) -> datetime:
        if v.tzinfo is not None:
            raise ValueError("unlock_local에는 시간대를 붙이지 마세요 (예: 2027-01-01T00:00:00)")
        return v

    # field_validator는 필드 하나만 볼 수 있어서, 두 필드(unlock_local, creator.timezone)가
    # 다 필요한 검사는 모델 전체가 만들어진 뒤(mode="after")에 한다.
    @model_validator(mode="after")
    def must_be_future(self) -> "CapsuleCreate":
        tz = ZoneInfo(self.creator.timezone)
        now_local = datetime.now(tz).replace(tzinfo=None)   # 그 사람 벽시계의 "지금"
        if self.unlock_local <= now_local:
            raise ValueError("개봉 시각이 이미 지났어요")
        return self


# ---------- DB 도우미 ----------

def utc_iso(dt: datetime | None) -> str | None:
    # DB 세션 시간대와 상관없이 항상 UTC로 응답 (예: 2026-12-31T15:00:00+00:00)
    return dt.astimezone(timezone.utc).isoformat() if dt else None


def get_or_create_user(conn: psycopg.Connection, person: PersonIn) -> int:
    """이메일로 사용자를 찾고, 없으면 만든다. 이미 있으면 이름은 덮어쓰지 않는다.

    DO NOTHING은 충돌 시 RETURNING으로 아무것도 안 돌려주기 때문에,
    값이 바뀌지 않는 UPDATE를 해서 기존 행의 id를 받아온다.
    """
    return conn.execute(
        """
        INSERT INTO users (email, name)
        VALUES (%s, %s)
        ON CONFLICT (email) DO UPDATE SET email = EXCLUDED.email
        RETURNING id
        """,
        (person.email, person.name),
    ).fetchone()[0]


def add_member(
    conn: psycopg.Connection, capsule_id: int, user_id: int, tz: str
) -> tuple[str, datetime] | None:
    """캡슐에 멤버를 추가하고 (개인 토큰 원문, 개봉 시각)을 돌려준다.

    추가하지 못하면 None. 이유는 세 가지:
    - 이미 멤버: UNIQUE (capsule_id, user_id) 충돌 → DO NOTHING → 0행
    - 봉인됨: NOT EXISTS 조건이 거짓 → SELECT가 0행 → INSERT할 것이 없음
    - 이 사람 시간대로는 개봉 시각이 이미 지남: 마지막 조건이 거짓 → 0행
    """
    member_token = new_token()
    # unlock_local(벽시계) AT TIME ZONE '그 사람 시간대' → 실제 개봉 순간(UTC)
    row = conn.execute(
        """
        INSERT INTO capsule_members
            (capsule_id, user_id, timezone, unlock_at_utc, access_token_hash)
        SELECT id, %s, %s, unlock_local AT TIME ZONE %s, %s
        FROM capsules
        WHERE id = %s
          -- 봉인 전일 때만: 개봉 시각이 이미 지난 멤버가 하나도 없어야 함.
          -- 확인과 추가가 쿼리 하나라서 그 사이에 틈이 없다.
          AND NOT EXISTS (
              SELECT 1
              FROM capsule_members
              WHERE capsule_id = %s
                AND unlock_at_utc <= now()
          )
          -- 새 멤버 자신의 개봉 시각도 미래여야 함.
          -- (자정이 먼저 오는 시간대로 참여해서 바로 편지를 읽거나, 캡슐을 일찍 봉인시키는 것 방지)
          AND (unlock_local AT TIME ZONE %s) > now()
        ON CONFLICT (capsule_id, user_id) DO NOTHING
        RETURNING unlock_at_utc
        """,
        (user_id, tz, tz, hash_token(member_token), capsule_id, capsule_id, tz),
    ).fetchone()
    if row is None:
        return None
    return member_token, row[0]


# 초대 토큰으로 캡슐 + 멤버 집계를 한 번에 가져오는 쿼리.
# LEFT JOIN: 멤버가 없어도 캡슐 행은 남김 / min(): 가장 이른 개봉 시각 = 봉인 시각
CAPSULE_BY_INVITE_SQL = """
    SELECT c.id,
           c.title,
           u.name                AS owner_name,
           c.unlock_local,
           count(m.id)           AS member_count,
           min(m.unlock_at_utc)  AS sealed_at_utc,
           coalesce(min(m.unlock_at_utc) <= now(), false) AS is_sealed
    FROM capsules c
    JOIN users u ON u.id = c.owner_id
    LEFT JOIN capsule_members m ON m.capsule_id = c.id
    WHERE c.invite_token = %s
    GROUP BY c.id, u.name
"""


def find_capsule_by_invite(conn: psycopg.Connection, invite_token: str) -> dict:
    row = conn.cursor(row_factory=dict_row).execute(
        CAPSULE_BY_INVITE_SQL, (invite_token,)
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="초대 링크를 찾을 수 없어요")
    return row


# ---------- API ----------

@app.post("/capsules", status_code=201)
def create_capsule(body: CapsuleCreate):
    invite_token = new_token()

    # with 블록 안의 쿼리는 모두 한 트랜잭션.
    # 정상 종료 → COMMIT, 중간에 예외 → ROLLBACK (캡슐만 생기고 멤버는 없는 상태 방지)
    with psycopg.connect(DATABASE_URL) as conn:
        user_id = get_or_create_user(conn, body.creator)
        capsule_id = conn.execute(
            """
            INSERT INTO capsules (title, owner_id, unlock_local, invite_token)
            VALUES (%s, %s, %s, %s)
            RETURNING id
            """,
            (body.title.strip(), user_id, body.unlock_local, invite_token),
        ).fetchone()[0]
        # 새 캡슐이라 충돌이 날 수 없으므로 항상 값이 있음
        member_token, unlock_at_utc = add_member(
            conn, capsule_id, user_id, body.creator.timezone
        )

    return {
        "capsule_id": capsule_id,
        "invite_token": invite_token,   # 친구들에게 공유: /invite/<invite_token>
        "member_token": member_token,   # 만든 사람 전용: /m/<member_token> (다시 볼 수 없음!)
        "unlock_at_utc": utc_iso(unlock_at_utc),
    }


@app.get("/invite/{invite_token}")
def get_invite(invite_token: str):
    with psycopg.connect(DATABASE_URL) as conn:
        c = find_capsule_by_invite(conn, invite_token)

    return {
        "title": c["title"],
        "owner_name": c["owner_name"],
        "unlock_local": c["unlock_local"].isoformat(),  # 벽시계 시각, 예: 2027-01-01T00:00:00
        "member_count": c["member_count"],
        "sealed_at_utc": utc_iso(c["sealed_at_utc"]),
        "is_sealed": c["is_sealed"],
    }


@app.post("/invite/{invite_token}/join", status_code=201)
def join_capsule(invite_token: str, person: PersonIn):
    with psycopg.connect(DATABASE_URL) as conn:
        c = find_capsule_by_invite(conn, invite_token)
        user_id = get_or_create_user(conn, person)
        result = add_member(conn, c["id"], user_id, person.timezone)

        if result is None:
            # 왜 실패했는지 구분: 이미 멤버인가, 봉인됐나.
            # HTTPException은 예외라서 with 블록이 ROLLBACK 한다 (새로 만든 user도 취소).
            already = conn.execute(
                "SELECT 1 FROM capsule_members WHERE capsule_id = %s AND user_id = %s",
                (c["id"], user_id),
            ).fetchone()
            if already:
                # 개인 링크를 다시 발급하지 않음: 이메일만 알면 남의 링크를 받아갈 수 있게 되므로.
                raise HTTPException(
                    status_code=409,
                    detail="이미 참여한 이메일이에요. 처음 받은 개인 링크를 사용해 주세요",
                )
            if c["is_sealed"]:
                raise HTTPException(status_code=409, detail="이미 봉인된 캡슐이에요")
            raise HTTPException(
                status_code=409,
                detail="선택한 시간대에서는 개봉 시각이 이미 지났어요. 시간대를 확인해 주세요",
            )
        member_token, unlock_at_utc = result

    return {
        "capsule_id": c["id"],
        "member_token": member_token,   # /m/<member_token> (다시 볼 수 없음!)
        "unlock_at_utc": utc_iso(unlock_at_utc),
    }
