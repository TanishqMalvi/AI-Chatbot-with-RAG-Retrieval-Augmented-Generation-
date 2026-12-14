"""Create one administrator using ADMIN_EMAIL and ADMIN_PASSWORD from the environment."""

import uuid
from datetime import UTC, datetime

from app.auth.jwt_handler import hash_password
from app.config import get_settings
from app.database import SessionLocal, init_db
from app.models.user import User


def main() -> None:
    settings = get_settings()
    email = settings.admin_email.lower().strip()
    password_bytes = settings.admin_password.encode("utf-8")
    if not email or not 12 <= len(password_bytes) <= 72:
        raise SystemExit("Set ADMIN_EMAIL and an ADMIN_PASSWORD of 12-72 UTF-8 bytes.")

    init_db()
    db = SessionLocal()
    try:
        if db.query(User).filter(User.email == email).first():
            raise SystemExit("An account already exists for ADMIN_EMAIL; no role changes were made.")
        db.add(
            User(
                id=str(uuid.uuid4()),
                email=email,
                hashed_password=hash_password(settings.admin_password),
                roles="admin,all-employees",
                created_at=datetime.now(UTC),
            )
        )
        db.commit()
        print("Administrator account created.")
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


if __name__ == "__main__":
    main()
