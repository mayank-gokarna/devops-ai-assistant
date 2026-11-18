from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import User, get_db
from ..security.auth import Perm, Role, create_token, get_current_user, hash_password, permissions_for, require, verify_password
from ..services import audit

router = APIRouter(prefix="/api", tags=["auth"])


class LoginIn(BaseModel):
    username: str
    password: str


def user_out(u: User) -> dict:
    return {"id": u.id, "username": u.username, "role": u.role, "is_active": u.is_active,
            "permissions": sorted(p.value for p in permissions_for(u.role))}


@router.post("/auth/login")
def login(body: LoginIn, db: Session = Depends(get_db)):
    user = db.scalar(select(User).where(User.username == body.username))
    if not user or not user.is_active or not verify_password(body.password, user.password_hash):
        audit.record(db, body.username, "auth.login_failed")
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid username or password")
    audit.record(db, user.username, "auth.login")
    return {"access_token": create_token(user), "token_type": "bearer", "user": user_out(user)}


@router.get("/auth/me")
def me(user: User = Depends(get_current_user)):
    return user_out(user)


class PasswordIn(BaseModel):
    current_password: str
    new_password: str = Field(min_length=10)


@router.post("/auth/password")
def change_password(body: PasswordIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if not verify_password(body.current_password, user.password_hash):
        raise HTTPException(400, "Current password is incorrect")
    user.password_hash = hash_password(body.new_password)
    db.commit()
    audit.record(db, user.username, "auth.password_changed")
    return {"ok": True}


# --- user management (admin) ---------------------------------------------------------------------
class UserIn(BaseModel):
    username: str = Field(min_length=2, max_length=64, pattern=r"^[A-Za-z0-9_.@-]+$")
    password: str | None = Field(default=None, min_length=10)
    role: Role = Role.viewer
    is_active: bool = True


@router.get("/users")
def list_users(_: User = Depends(require(Perm.MANAGE_USERS)), db: Session = Depends(get_db)):
    return [user_out(u) for u in db.scalars(select(User).order_by(User.id))]


@router.post("/users", status_code=201)
def create_user(body: UserIn, admin: User = Depends(require(Perm.MANAGE_USERS)), db: Session = Depends(get_db)):
    if not body.password:
        raise HTTPException(400, "Password required")
    if db.scalar(select(User).where(User.username == body.username)):
        raise HTTPException(409, "Username already exists")
    u = User(username=body.username, password_hash=hash_password(body.password), role=body.role.value,
             is_active=body.is_active)
    db.add(u)
    db.commit()
    audit.record(db, admin.username, "user.created", u.username, role=u.role)
    return user_out(u)


@router.put("/users/{user_id}")
def update_user(user_id: int, body: UserIn, admin: User = Depends(require(Perm.MANAGE_USERS)),
                db: Session = Depends(get_db)):
    u = db.get(User, user_id)
    if not u:
        raise HTTPException(404, "User not found")
    if u.id == admin.id and (body.role != Role.admin or not body.is_active):
        raise HTTPException(400, "You cannot demote or disable yourself")
    u.role, u.is_active = body.role.value, body.is_active
    if body.password:
        u.password_hash = hash_password(body.password)
    db.commit()
    audit.record(db, admin.username, "user.updated", u.username, role=u.role, active=u.is_active)
    return user_out(u)


@router.delete("/users/{user_id}", status_code=204)
def delete_user(user_id: int, admin: User = Depends(require(Perm.MANAGE_USERS)), db: Session = Depends(get_db)):
    u = db.get(User, user_id)
    if not u:
        raise HTTPException(404, "User not found")
    if u.id == admin.id:
        raise HTTPException(400, "You cannot delete yourself")
    u.is_active = False  # soft delete keeps audit/chat references valid
    u.username = f"{u.username}#deleted{u.id}"
    db.commit()
    audit.record(db, admin.username, "user.deleted", u.username)
