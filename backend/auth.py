from datetime import datetime, timedelta
from typing import Optional
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, EmailStr
from passlib.context import CryptContext
from jose import jwt
import os
from dotenv import load_dotenv

from backend.database import get_users_collection, get_database

load_dotenv()

SECRET_KEY = os.getenv("SECRET_KEY", "change_this_in_production")
ALGORITHM = os.getenv("ALGORITHM", "HS256")
ACCESS_TOKEN_EXPIRE_MINUTES = int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", "30"))

pwd_context = CryptContext(schemes=["pbkdf2_sha256"], deprecated="auto")
router = APIRouter(tags=["auth"])

class UserCreate(BaseModel):
    email: EmailStr
    password: str

class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"

def verify_password(plain, hashed):
    return pwd_context.verify(plain, hashed)

def get_password_hash(password):
    return pwd_context.hash(password)

@router.post("/register", response_model=dict)
def register(user: UserCreate):
    # Use the patients collection as the single user store
    db = get_database()
    patients = db["patients"]
    existing = patients.find_one({"email": user.email})
    if existing:
        raise HTTPException(status_code=400, detail="Email already registered")
    hashed = get_password_hash(user.password)
    doc = {"email": user.email, "hashed_password": hashed, "created_at": datetime.utcnow().isoformat(), "role": "patient"}
    res = patients.insert_one(doc)
    return {"inserted_id": str(res.inserted_id)}

@router.post("/login", response_model=TokenOut)
def login(user: UserCreate):
    db = get_database()
    patients = db["patients"]
    db_user = patients.find_one({"email": user.email})
    if not db_user:
        raise HTTPException(status_code=401, detail="Invalid credentials")
    hashed = db_user.get("hashed_password") or db_user.get("password")
    if not verify_password(user.password, hashed):
        raise HTTPException(status_code=401, detail="Invalid credentials")
    expire = datetime.utcnow() + timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    to_encode = {"sub": user.email, "exp": expire}
    token = jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)
    # store token for fallback DB if supported
    try:
        db = get_database()
        if hasattr(db, "store_token"):
            db.store_token(token, user.email)
    except Exception:
        pass
    return {"access_token": token, "token_type": "bearer"}
