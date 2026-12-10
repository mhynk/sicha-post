"""db/migrations 의 SQL 파일을 순서대로 실행하는 간단한 마이그레이션 도구.

사용법 (backend 폴더에서):
    python migrate.py                 # 아직 안 한 마이그레이션 실행
    python migrate.py --status        # 어떤 게 적용됐는지 확인만
    python migrate.py --baseline 003  # 001~003은 "이미 적용됨"으로 기록만 (실행 X)
"""

import argparse
import os
from pathlib import Path

import psycopg
from dotenv import load_dotenv

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "db" / "migrations"

CREATE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version     TEXT PRIMARY KEY,
    applied_at  TIMESTAMPTZ NOT NULL DEFAULT now()
)
"""


def migration_files() -> list[Path]:
    # 파일 이름 순 정렬 → 001, 002, 003 ... 순서가 보장됨 (그래서 앞자리 0 채우기가 중요!)
    return sorted(MIGRATIONS_DIR.glob("*.sql"))


def applied_versions(conn: psycopg.Connection) -> set[str]:
    rows = conn.execute("SELECT version FROM schema_migrations").fetchall()
    return {row[0] for row in rows}


def migrate(conn: psycopg.Connection) -> None:
    done = applied_versions(conn)
    pending = [f for f in migration_files() if f.stem not in done]

    if not pending:
        print("적용할 마이그레이션이 없어요. 최신 상태입니다.")
        return

    for path in pending:
        print(f"→ {path.name} 실행 중...", end=" ")
        sql = path.read_text(encoding="utf-8")
        # with 블록이 정상 종료되면 COMMIT, 예외가 나면 ROLLBACK.
        # SQL 실행과 기록 INSERT가 같은 트랜잭션이라 "실행됐는데 기록 안 됨" 같은 상태가 안 생김.
        with conn.transaction():
            conn.execute(sql)
            conn.execute(
                "INSERT INTO schema_migrations (version) VALUES (%s)",
                (path.stem,),
            )
        print("완료")


def baseline(conn: psycopg.Connection, upto: str) -> None:
    """upto 번호까지의 파일을 실행하지 않고 '적용됨'으로만 기록한다."""
    targets = [f for f in migration_files() if f.stem.split("_")[0] <= upto]
    if not targets:
        raise SystemExit(f"'{upto}' 이하의 마이그레이션 파일이 없어요.")

    with conn.transaction():
        for path in targets:
            conn.execute(
                "INSERT INTO schema_migrations (version) VALUES (%s) "
                "ON CONFLICT (version) DO NOTHING",
                (path.stem,),
            )
            print(f"✓ {path.name} 을(를) 적용됨으로 기록 (실행하지 않음)")


def status(conn: psycopg.Connection) -> None:
    done = applied_versions(conn)
    for path in migration_files():
        mark = "[x]" if path.stem in done else "[ ]"
        print(f"{mark} {path.name}")


def main() -> None:
    parser = argparse.ArgumentParser(description="SQL 마이그레이션 실행기")
    parser.add_argument("--status", action="store_true", help="적용 상태만 출력")
    parser.add_argument(
        "--baseline",
        metavar="NNN",
        help="NNN 번까지를 실행 없이 적용됨으로 기록 (이미 테이블이 있는 DB용)",
    )
    args = parser.parse_args()

    load_dotenv()
    database_url = os.environ["DATABASE_URL"]

    # autocommit=True: 트랜잭션을 우리가 conn.transaction()으로 직접 관리하겠다는 뜻.
    with psycopg.connect(database_url, autocommit=True) as conn:
        conn.execute(CREATE_TABLE_SQL)

        if args.status:
            status(conn)
        elif args.baseline:
            baseline(conn, args.baseline)
        else:
            migrate(conn)


if __name__ == "__main__":
    main()
