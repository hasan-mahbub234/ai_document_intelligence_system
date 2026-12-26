from fastapi import APIRouter, Depends, HTTPException, Response, status
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user, rate_limit
from app.core.config import settings
from app.core.security import create_access_token, hash_password, verify_password
from app.db.session import get_db
from app.models import User, UserRole
from app.schemas.api import LoginRequest, RegisterRequest, TokenOut, UserOut

router = APIRouter(prefix="/auth", tags=["auth"])

# constant-time-ish defence against user enumeration: always run one Argon2 verify
_DUMMY_HASH = hash_password("dummy-password-for-timing-1")


def _issue(response: Response, user: User) -> TokenOut:
    token = create_access_token(user.id, user.role.value)
    response.set_cookie(
        settings.cookie_name, token, max_age=settings.jwt_expire_minutes * 60, httponly=True,
        secure=settings.cookie_secure, samesite="strict", path="/",
    )
    return TokenOut(access_token=token, expires_in=settings.jwt_expire_minutes * 60,
                    user=UserOut.model_validate(user))


async def _authenticate(db: AsyncSession, email: str, password: str) -> User:
    user = await db.scalar(select(User).where(func.lower(User.email) == email.lower()))
    ok = verify_password(password, user.hashed_password if user else _DUMMY_HASH)
    if not user or not ok or not user.is_active:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid email or password")
    return user


@router.post("/register", response_model=TokenOut, status_code=201,
             dependencies=[Depends(rate_limit("register", "login_rate_limit_per_minute"))])
async def register(body: RegisterRequest, response: Response, db: AsyncSession = Depends(get_db)):
    if not settings.allow_registration:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Registration is disabled on this server")
    exists = await db.scalar(select(User.id).where(func.lower(User.email) == body.email.lower()))
    if exists:
        raise HTTPException(status.HTTP_409_CONFLICT, "An account with this email already exists")
    is_first = (await db.scalar(select(func.count()).select_from(User))) == 0
    user = User(email=body.email.lower(), full_name=body.full_name, hashed_password=hash_password(body.password),
                role=UserRole.admin if is_first else UserRole.reviewer)
    db.add(user)
    await db.commit()
    await db.refresh(user)
    return _issue(response, user)


@router.post("/login", response_model=TokenOut,
             dependencies=[Depends(rate_limit("login", "login_rate_limit_per_minute"))])
async def login(body: LoginRequest, response: Response, db: AsyncSession = Depends(get_db)):
    user = await _authenticate(db, body.email, body.password)
    return _issue(response, user)


@router.post("/token", response_model=TokenOut, include_in_schema=True,
             dependencies=[Depends(rate_limit("login", "login_rate_limit_per_minute"))],
             summary="OAuth2 password flow (used by the Swagger 'Authorize' button)")
async def token(response: Response, form: OAuth2PasswordRequestForm = Depends(), db: AsyncSession = Depends(get_db)):
    user = await _authenticate(db, form.username, form.password)
    return _issue(response, user)


@router.post("/logout", status_code=204)
async def logout(response: Response):
    response.delete_cookie(settings.cookie_name, path="/")


@router.get("/me", response_model=UserOut)
async def me(user: User = Depends(get_current_user)):
    return user
