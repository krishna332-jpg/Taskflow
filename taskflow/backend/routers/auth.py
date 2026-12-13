import os
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from pydantic import BaseModel
from google.oauth2 import id_token as google_id_token
from google.auth.transport import requests as google_requests
from google.auth.exceptions import TransportError
from database import get_db, User
from auth_utils import create_access_token, generate_invite_code, get_current_user

router = APIRouter()

GOOGLE_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID", "")

class GoogleAuthRequest(BaseModel):
    id_token: str
    nonce: str = ""

def verify_google_token(token: str, nonce: str) -> dict:
    """Verify the Google ID token server-side. Never trust identity data sent by the client."""
    if not GOOGLE_CLIENT_ID:
        raise HTTPException(status_code=500, detail="Server is missing GOOGLE_CLIENT_ID.")
    try:
        claims = google_id_token.verify_oauth2_token(token, google_requests.Request(), GOOGLE_CLIENT_ID)
    except TransportError:
        raise HTTPException(status_code=503, detail="Could not reach Google to verify sign-in. Please try again.")
    except ValueError:
        raise HTTPException(status_code=401, detail="Invalid Google sign-in token.")
    if claims.get("iss") not in ("accounts.google.com", "https://accounts.google.com"):
        raise HTTPException(status_code=401, detail="Invalid token issuer.")
    if not claims.get("email") or not claims.get("email_verified"):
        raise HTTPException(status_code=401, detail="Google email is not verified.")
    if not nonce or claims.get("nonce") != nonce:
        raise HTTPException(status_code=401, detail="Sign-in session mismatch. Please try again.")
    return claims

def user_to_dict(user: User):
    return {
        "id": user.id,
        "email": user.email,
        "username": user.username,
        "full_name": user.full_name,
        "picture": user.picture,
        "invite_code": user.invite_code,
    }

@router.post("/google")
def google_auth(req: GoogleAuthRequest, db: Session = Depends(get_db)):
    claims = verify_google_token(req.id_token, req.nonce)
    email = claims["email"].lower()
    full_name = claims.get("name", "")
    picture = claims.get("picture", "")
    google_id = claims.get("sub", "")
    user = db.query(User).filter(User.email == email).first()
    if not user:
        username = email.split("@")[0]
        base_username = username
        i = 1
        while db.query(User).filter(User.username == username).first():
            username = f"{base_username}{i}"
            i += 1
        code = generate_invite_code()
        while db.query(User).filter(User.invite_code == code).first():
            code = generate_invite_code()
        user = User(
            email=email,
            username=username,
            full_name=full_name or username,
            picture=picture,
            google_id=google_id,
            invite_code=code,
        )
        db.add(user)
        db.commit()
        db.refresh(user)
    else:
        # Keep profile data fresh
        if full_name: user.full_name = full_name
        if picture: user.picture = picture
        if google_id and not user.google_id: user.google_id = google_id
        if not user.invite_code:
            code = generate_invite_code()
            while db.query(User).filter(User.invite_code == code).first():
                code = generate_invite_code()
            user.invite_code = code
        db.commit()

    token = create_access_token({"sub": user.email})
    return {"access_token": token, "token_type": "bearer", "user": user_to_dict(user)}

@router.get("/me")
def me(current_user: User = Depends(get_current_user)):
    return user_to_dict(current_user)
