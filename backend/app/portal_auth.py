"""Persistent portal accounts and sessions; manage accounts with python -m app.portal_auth."""

import argparse
import hashlib
import json
import logging
import os
import re
import secrets
import sqlite3
import time
from contextlib import closing, contextmanager
from getpass import getpass
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field, StringConstraints

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/auth", tags=["portal"])
COOKIE = "zeed_session"
SESSION_SECONDS = 8 * 60 * 60
SCOPE_CK = "scope.central_kitchen"
SCOPE_BRANCH = "scope.branch"
SCOPES = {SCOPE_CK: "CENTRAL_KITCHEN", SCOPE_BRANCH: "BRANCH"}
WITHDRAWALS_CK = "withdrawals.central_kitchen"
WITHDRAWALS_BRANCH = "withdrawals.branch"
# Withdrawal report permissions by report scope; independent of food_cost.view and the data scopes.
WITHDRAWAL_PERMISSIONS = {"CENTRAL_KITCHEN": WITHDRAWALS_CK, "BRANCH": WITHDRAWALS_BRANCH}
WASTE_CK = "waste.central_kitchen"
WASTE_BRANCH = "waste.branch"
STOCK_MOVEMENT = "stock_movement.view"
PNL_VIEW = "pnl.view"
PERMISSIONS = {"recipes.view", "recipes.edit", "recipes.publish", "material_cost.view", "food_cost.view",
               *SCOPES, *WITHDRAWAL_PERMISSIONS.values(), WASTE_CK, WASTE_BRANCH, STOCK_MOVEMENT, PNL_VIEW}
SCHEMA_VERSION = 3


def with_default_scopes(values: set[str]) -> set[str]:
    """Accounts without any data scope (including legacy accounts) see both Central Kitchen and Branch data."""
    return values if values & SCOPES.keys() else values | SCOPES.keys()


def normalize_permissions(permissions: list[str]) -> list[str]:
    values = set(permissions)
    if values - PERMISSIONS:
        raise ValueError("Unknown permissions: " + ", ".join(sorted(values - PERMISSIONS)))
    if "recipes.publish" in values:
        values.add("recipes.edit")
    if "recipes.edit" in values:
        values.add("recipes.view")
    return sorted(with_default_scopes(values))


def allowed_recipe_types(user: dict | None) -> set[str]:
    """Recipe types the caller may access; API-key callers (no portal user) may access all."""
    if user is None:
        return set(SCOPES.values())
    return {recipe_type for scope, recipe_type in SCOPES.items() if scope in user["permissions"]}


@contextmanager
def database():
    path = Path(os.environ.get("PORTAL_AUTH_DB", str(Path(__file__).resolve().parent.parent / "data" / "portal.sqlite3")))
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=10)) as db:
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE IF NOT EXISTS users (
                username TEXT PRIMARY KEY, password_hash TEXT NOT NULL,
                admin INTEGER NOT NULL, permissions TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS sessions (
                token_hash TEXT PRIMARY KEY, username TEXT NOT NULL,
                csrf TEXT NOT NULL, expires INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS attempts (
                bucket TEXT PRIMARY KEY, count INTEGER NOT NULL, until INTEGER NOT NULL
            );
        """)
        if db.execute("PRAGMA user_version").fetchone()[0] < SCHEMA_VERSION:
            migrate(db)
        yield db


def migrate(db):
    db.execute("BEGIN IMMEDIATE")
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version < 1:
        # Withdrawal reports used to require food_cost.view plus the data scope; keep that access.
        for row in db.execute("SELECT username, permissions FROM users").fetchall():
            values = set(json.loads(row["permissions"]))
            if "food_cost.view" in values:
                values |= {WITHDRAWAL_PERMISSIONS[SCOPES[scope]]
                           for scope in with_default_scopes(values) & SCOPES.keys()}
                db.execute("UPDATE users SET permissions=? WHERE username=?",
                           (json.dumps(sorted(values)), row["username"]))
    if version < 2:
        db.execute("ALTER TABLE users ADD COLUMN waste_branches TEXT NOT NULL DEFAULT '[]'")
    if version < 3:
        db.execute("ALTER TABLE users ADD COLUMN stock_branches TEXT NOT NULL DEFAULT '[]'")
    db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
    db.commit()


def password_hash(password: str, salt: str | None = None) -> str:
    salt = salt or secrets.token_hex(16)
    digest = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt),
                            n=32768, r=8, p=3, maxmem=64 * 1024 * 1024).hex()
    return f"{salt}:{digest}"


def save_user(username: str, password: str, admin: bool, permissions: list[str], *,
              waste_branches: list[str] | None = None, stock_branches: list[str] | None = None):
    username = username.strip().lower()
    if not re.fullmatch(r"[a-z0-9_.-]{1,64}", username):
        raise ValueError("Username must contain 1-64 ASCII letters, digits, _, . or -")
    if not 12 <= len(password) <= 256:
        raise ValueError("Password must contain 12-256 characters")
    permissions = normalize_permissions(permissions)
    encoded = password_hash(password)
    with database() as db:
        db.execute(
            """INSERT INTO users(username,password_hash,admin,permissions,waste_branches,stock_branches,active)
               VALUES(?,?,?,?,?,?,1)
               ON CONFLICT(username) DO UPDATE SET password_hash=excluded.password_hash,
               admin=excluded.admin,permissions=excluded.permissions,
               waste_branches=CASE WHEN ? THEN excluded.waste_branches ELSE users.waste_branches END,
               stock_branches=CASE WHEN ? THEN excluded.stock_branches ELSE users.stock_branches END,active=1""",
            (username, encoded, int(admin), json.dumps(permissions), json.dumps(waste_branches or []),
             json.dumps(stock_branches or []), waste_branches is not None, stock_branches is not None),
        )
        db.execute("DELETE FROM sessions WHERE username=?", (username,))
        db.commit()


def public_user(row) -> dict:
    permissions = PERMISSIONS if row["admin"] else with_default_scopes(set(json.loads(row["permissions"])))
    return {"username": row["username"], "admin": bool(row["admin"]), "permissions": sorted(permissions)}


def current_session(request: Request) -> dict:
    token = request.cookies.get(COOKIE)
    if not token:
        raise HTTPException(401, "กรุณาเข้าสู่ระบบ")
    with database() as db:
        row = db.execute(
            """SELECT u.*,s.csrf FROM sessions s JOIN users u ON u.username=s.username
               WHERE s.token_hash=? AND s.expires>? AND u.active=1""",
            (hashlib.sha256(token.encode()).hexdigest(), int(time.time())),
        ).fetchone()
    if row is None:
        raise HTTPException(401, "Session หมดอายุ กรุณาเข้าสู่ระบบอีกครั้ง")
    user = public_user(row)
    user["waste_branches"] = json.loads(row["waste_branches"])
    user["stock_branches"] = json.loads(row["stock_branches"])
    user["csrf_token"] = row["csrf"]
    request.state.portal_user = user
    return user


def check_csrf(request: Request, user: dict):
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        supplied = request.headers.get("X-CSRF-Token", "")
        if not secrets.compare_digest(supplied.encode(), user["csrf_token"].encode()):
            raise HTTPException(403, "Invalid CSRF token")


def require_permission(request: Request, permission: str | None = None, *, admin=False):
    user = current_session(request)
    check_csrf(request, user)
    if (admin and not user["admin"]) or (permission and permission not in user["permissions"]):
        raise HTTPException(403, "ไม่มีสิทธิ์เข้าถึงฟังก์ชันนี้")
    return user


class LoginIn(BaseModel):
    username: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
    password: str = Field(min_length=1, max_length=256)


@router.post("/login")
def login(data: LoginIn, request: Request, response: Response):
    # A custom header requires preflight for cross-origin requests; CORS is not enabled.
    if request.headers.get("X-Portal-Request") != "1":
        raise HTTPException(403, "Invalid login request")
    username = data.username.lower()
    now = int(time.time())
    address = request.client.host if request.client else "unknown"
    buckets = [hashlib.sha256(value.encode()).hexdigest() for value in (f"ip:{address}", f"user:{username}")]
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("DELETE FROM attempts WHERE until<=?", (now,))
        for bucket in buckets:
            row = db.execute("SELECT count FROM attempts WHERE bucket=?", (bucket,)).fetchone()
            if row and row["count"] >= 10:
                logger.warning("Portal login rate limit reached")
                raise HTTPException(429, "เข้าสู่ระบบไม่สำเร็จหลายครั้ง กรุณารอ 15 นาที")
        for bucket in buckets:
            db.execute(
                """INSERT INTO attempts VALUES(?,1,?)
                   ON CONFLICT(bucket) DO UPDATE SET count=count+1""", (bucket, now + 900))
        db.commit()
        row = db.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
        stored = row["password_hash"] if row else "00" * 16 + ":" + "00" * 64
        valid = secrets.compare_digest(password_hash(data.password, stored.split(":")[0]), stored)
        if not valid or row is None or not row["active"]:
            logger.warning("Portal login rejected")
            raise HTTPException(401, "Username หรือ Password ไม่ถูกต้อง")
        db.execute("BEGIN IMMEDIATE")
        latest = db.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
        if latest is None or not latest["active"] or latest["password_hash"] != stored:
            logger.warning("Portal login rejected after account update")
            raise HTTPException(401, "Username หรือ Password ไม่ถูกต้อง")
        row = latest
        token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        db.execute("DELETE FROM sessions WHERE expires<=?", (now,))
        db.execute("INSERT INTO sessions VALUES(?,?,?,?)",
                   (hashlib.sha256(token.encode()).hexdigest(), username, csrf, now + SESSION_SECONDS))
        db.execute("DELETE FROM attempts WHERE bucket=?", (buckets[1],))
        db.execute("UPDATE attempts SET count=count-1 WHERE bucket=?", (buckets[0],))
        db.commit()
    response.set_cookie(COOKIE, token, max_age=SESSION_SECONDS, httponly=True,
                        secure=os.environ.get("PORTAL_COOKIE_SECURE", "true").lower() != "false",
                        samesite="strict", path="/")
    response.headers["Cache-Control"] = "no-store"
    logger.info("Portal login succeeded username=%s", username)
    return {**public_user(row), "csrf_token": csrf}


@router.get("/me")
def me(response: Response, user: Annotated[dict, Depends(current_session)]):
    response.headers["Cache-Control"] = "no-store"
    return user


@router.post("/logout", status_code=204)
def logout(request: Request, response: Response, user: Annotated[dict, Depends(current_session)]):
    check_csrf(request, user)
    token = request.cookies[COOKIE]
    with database() as db:
        db.execute("DELETE FROM sessions WHERE token_hash=?", (hashlib.sha256(token.encode()).hexdigest(),))
        db.commit()
    response.delete_cookie(COOKIE, path="/", samesite="strict")
    response.headers["Cache-Control"] = "no-store"


users_router = APIRouter(prefix="/api/v1/admin/users", tags=["portal"])


def require_admin(request: Request) -> dict:
    return require_permission(request, admin=True)


def account(row) -> dict:
    return {"username": row["username"], "admin": bool(row["admin"]), "active": bool(row["active"]),
            "permissions": sorted(with_default_scopes(set(json.loads(row["permissions"])))),
            "waste_branches": json.loads(row["waste_branches"]),
            "stock_branches": json.loads(row["stock_branches"])}


Branches = list[Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9_-]{1,32}$")]] | None


class UserIn(BaseModel):
    admin: bool = False
    active: bool = True
    permissions: list[str] = Field(default_factory=list, max_length=len(PERMISSIONS))
    password: str | None = Field(default=None, max_length=256)
    waste_branches: Branches = Field(default=None, max_length=250)
    stock_branches: Branches = Field(default=None, max_length=250)


class NewUserIn(UserIn):
    username: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
    password: str = Field(min_length=12, max_length=256)


@users_router.get("")
def list_users(response: Response, _: Annotated[dict, Depends(require_admin)]):
    response.headers["Cache-Control"] = "no-store"
    with database() as db:
        return [account(row) for row in db.execute("SELECT * FROM users ORDER BY username")]


@users_router.post("", status_code=201)
def create_user(data: NewUserIn, user: Annotated[dict, Depends(require_admin)]):
    username = data.username.lower()
    with database() as db:
        if db.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
            raise HTTPException(409, "มีผู้ใช้นี้อยู่แล้ว")
    try:
        save_user(username, data.password, data.admin, data.permissions, waste_branches=data.waste_branches,
                  stock_branches=data.stock_branches)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if not data.active:
        set_active(username, False)
    logger.info("Portal user created username=%s by=%s", username, user["username"])
    with database() as db:
        return account(db.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone())


@users_router.put("/{username}")
def update_user(username: str, data: UserIn, user: Annotated[dict, Depends(require_admin)]):
    username = username.strip().lower()
    if username == user["username"] and (not data.admin or not data.active):
        raise HTTPException(422, "ไม่สามารถยกเลิกสิทธิ์ผู้ดูแลหรือปิดบัญชีของตัวเองได้")
    if data.password is not None and not 12 <= len(data.password) <= 256:
        raise HTTPException(422, "Password ต้องมี 12-256 ตัวอักษร")
    try:
        permissions = normalize_permissions(data.permissions)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    with database() as db:
        row = db.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
        if row is None:
            raise HTTPException(404, "ไม่พบผู้ใช้")
        encoded = password_hash(data.password) if data.password else row["password_hash"]
        branches = row["waste_branches"] if data.waste_branches is None else json.dumps(data.waste_branches)
        stock = row["stock_branches"] if data.stock_branches is None else json.dumps(data.stock_branches)
        db.execute("UPDATE users SET password_hash=?,admin=?,permissions=?,active=?,waste_branches=?,stock_branches=?"
                   " WHERE username=?",
                   (encoded, int(data.admin), json.dumps(permissions), int(data.active), branches, stock, username))
        # Permissions are read per request, so only password changes or deactivation need to end sessions.
        if data.password or not data.active:
            db.execute("DELETE FROM sessions WHERE username=?", (username,))
        db.commit()
        logger.info("Portal user updated username=%s by=%s", username, user["username"])
        return account(db.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone())


@users_router.post("/{username}/revoke-sessions", status_code=204)
def revoke_sessions(username: str, user: Annotated[dict, Depends(require_admin)]):
    with database() as db:
        db.execute("DELETE FROM sessions WHERE username=?", (username.strip().lower(),))
        db.commit()
    logger.info("Portal sessions revoked username=%s by=%s", username, user["username"])


def set_active(username: str, active: bool) -> bool:
    with database() as db:
        result = db.execute("UPDATE users SET active=? WHERE username=?", (int(active), username))
        if not active:
            db.execute("DELETE FROM sessions WHERE username=?", (username,))
        db.commit()
        return bool(result.rowcount)


def main():
    from dotenv import load_dotenv

    load_dotenv()
    parser = argparse.ArgumentParser(description="Manage Have a Zeed Portal accounts")
    parser.add_argument("action", choices=["set-user", "disable-user", "list-users"])
    parser.add_argument("username", nargs="?")
    parser.add_argument("--admin", action="store_true")
    parser.add_argument("--permissions", default="", help="Comma-separated: " + ", ".join(sorted(PERMISSIONS)))
    args = parser.parse_args()
    try:
        if args.action == "list-users":
            with database() as db:
                for row in db.execute("SELECT * FROM users ORDER BY username"):
                    print(json.dumps({**public_user(row), "active": bool(row["active"])}, ensure_ascii=False))
        elif not args.username:
            parser.error("username is required")
        elif args.action == "set-user":
            password = getpass("Password (12-256 characters): ")
            if password != getpass("Confirm password: "):
                parser.error("Passwords do not match")
            save_user(args.username, password, args.admin, [p.strip() for p in args.permissions.split(",") if p.strip()])
            print("Account saved; existing sessions revoked.")
        else:
            with database() as db:
                result = db.execute("UPDATE users SET active=0 WHERE username=?", (args.username.strip().lower(),))
                if not result.rowcount:
                    parser.error("User not found")
                db.execute("DELETE FROM sessions WHERE username=?", (args.username.strip().lower(),))
                db.commit()
            print("Account disabled; sessions revoked.")
    except (ValueError, sqlite3.Error, OSError) as exc:
        parser.exit(1, f"Account operation failed: {exc}\n")


if __name__ == "__main__":
    main()
