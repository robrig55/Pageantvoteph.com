"""Make an existing account a superadmin (the first one on a site; after that, superadmins use Edit user).

    python tools/set_superadmin.py someone@example.com
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import func, select  # noqa: E402

from app.db import SessionLocal  # noqa: E402
from app.models import Role, User  # noqa: E402
from app.services import store  # noqa: E402


def main() -> None:
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    with SessionLocal() as db:
        found = db.scalars(select(User).where(func.lower(User.email) == sys.argv[1].strip().lower(), User.removed.is_(False),
                                              User.disabled.is_(False), User.merged.is_(False))).all()
        if len(found) != 1:
            sys.exit(f"Expected one active account with that email, found {len(found)}. Nothing changed.")
        u = found[0]
        if not u.email_verified:
            sys.exit("That account's email isn't verified. Nothing changed.")
        old, new = store.diff(u, {"role": Role.superadmin})
        store.log(db, u.id, u, "updated", old, new)
        db.commit()
        print("Superadmins:", ", ".join(f"{x.name} (#{x.id})" for x in db.scalars(select(User).where(User.role == Role.superadmin))))


if __name__ == "__main__":
    main()
