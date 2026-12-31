"""Roles: user, admin, superadmin. Only a superadmin can change a superadmin's account."""
import pytest

from app.models import OAuthAccount, Role, User

from test_app import make_user

FORM = {"first_name": "Test", "last_name": "Person"}


@pytest.fixture
def people(db):
    return {"boss": make_user(db, "boss@example.com", role=Role.superadmin),
            "admin": make_user(db, "admin@example.com", role=Role.admin),
            "admin2": make_user(db, "admin2@example.com", role=Role.admin),
            "user": make_user(db, "user@example.com")}


def set_role(browser, u, role):
    return browser.post(f"/users/{u.id}/edit", {**FORM, "email": u.email, "email_verified": "1", "role": role})


def role_of(db, u):
    db.expire_all()
    return db.get(User, u.id).role


def test_admin_changes_other_admins(browser, db, people):
    browser.login("admin@example.com", "password123")
    page = browser.get(f"/users/{people['admin2'].id}/edit").text
    assert '<option value="admin" selected>Admin' in page and 'value="superadmin"' not in page and "vip" not in page.lower()
    assert set_role(browser, people["admin2"], "user").status_code == 303
    assert role_of(db, people["admin2"]) == Role.user
    assert set_role(browser, people["admin2"], "admin").status_code == 303
    assert role_of(db, people["admin2"]) == Role.admin


def test_admin_cannot_make_a_superadmin(browser, db, people):
    browser.login("admin@example.com", "password123")
    for who in ("user", "admin2"):
        before = role_of(db, people[who])
        assert set_role(browser, people[who], "superadmin").status_code == 400
        assert role_of(db, people[who]) == before
    set_role(browser, people["admin"], "superadmin")  # nor themselves
    assert role_of(db, people["admin"]) == Role.admin


def test_admin_cannot_touch_a_superadmin(browser, db, people):
    boss = people["boss"]
    db.add(OAuthAccount(user_id=boss.id, provider="google", uid="g-1"))
    db.commit()
    browser.login("admin@example.com", "password123")
    assert browser.get(f"/users/{boss.id}/edit").status_code == 303
    page = browser.get(f"/users/{boss.id}").text
    assert "Superadmin" in page and f"/users/{boss.id}/simulate" not in page and f"/users/{boss.id}/edit" not in page
    listing = browser.get("/manage/users").text
    assert f"/users/{boss.id}/block" not in listing and f"/users/{people['admin2'].id}/block" in listing
    assert set_role(browser, boss, "user").status_code == 303
    for action in ("block", "enable-auto-block", "disable", "remove", "simulate", "bonus", "merge", "give-premium"):
        browser.post(f"/users/{boss.id}/{action}", {"amount": "5", "currency": "USD"})
    # merging the superadmin into another account would hand over their sign-ins
    browser.post(f"/users/{people['user'].id}/merge", {"user_url": f"https://x.test/users/{boss.id}"})
    db.expire_all()
    u = db.get(User, boss.id)
    assert (u.role, u.email, u.first_name) == (Role.superadmin, "boss@example.com", boss.first_name)
    assert not (u.blocked or u.auto_block or u.disabled or u.removed or u.merged)
    assert [a.uid for a in u.oauth_accounts] == ["g-1"]
    assert f"/users/{people['admin'].id}" in browser.get("/manage/users").text  # still themselves, not simulating


def test_superadmin_manages_everyone(browser, db, people):
    other = make_user(db, "boss2@example.com", role=Role.superadmin)
    browser.login("boss@example.com", "password123")
    assert 'value="superadmin"' in browser.get(f"/users/{people['admin'].id}/edit").text
    assert set_role(browser, people["admin"], "superadmin").status_code == 303
    assert role_of(db, people["admin"]) == Role.superadmin
    assert set_role(browser, other, "admin").status_code == 303
    assert role_of(db, other) == Role.admin
    assert browser.get("/manage/health").status_code == 200


def test_simulation_ends_when_target_becomes_superadmin(browser, db, people):
    browser.login("admin@example.com", "password123")
    browser.post(f"/users/{people['admin2'].id}/simulate")
    assert "admin2@example.com" in browser.get("/users/me").text
    db.get(User, people["admin2"].id).role = Role.superadmin
    db.commit()
    page = browser.get("/users/me").text
    assert "admin@example.com" in page and "admin2@example.com" not in page


def test_plain_user_cannot_change_roles(browser, db, people):
    browser.login("user@example.com", "password123")
    assert set_role(browser, people["admin"], "user").status_code == 404
    set_role(browser, people["user"], "admin")
    assert role_of(db, people["user"]) == Role.user


def test_admin_cannot_add_sponsorship_for_a_superadmin(browser, db, people):
    from app.models import Bonus
    from test_app import make_pageant
    theirs, _ = make_pageant(db, people["boss"])
    other, _ = make_pageant(db, people["admin2"])
    money = {"amount": "50", "currency": "USD"}
    browser.login("admin@example.com", "password123")
    browser.post(f"/users/{people['boss'].id}/account/{theirs.id}/sponsorship", money)
    assert db.query(Bonus).count() == 0
    browser.post(f"/users/{people['admin2'].id}/account/{other.id}/sponsorship", money)
    assert [b.user_id for b in db.query(Bonus)] == [people["admin2"].id]
