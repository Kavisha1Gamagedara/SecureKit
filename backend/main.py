# backend/main.py
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from .securekit.logger import log_security_event
from fastapi.responses import JSONResponse

# Load env vars from .env (project root or backend/.env) for local dev.
_BACKEND_DIR = Path(__file__).resolve().parent
_PROJECT_ROOT = _BACKEND_DIR.parent
load_dotenv(_PROJECT_ROOT / ".env", override=False)
load_dotenv(_BACKEND_DIR / ".env", override=False)

# 👇 NEW: Import the database connection to run the check
from .database import get_database
# 👇 NEW: Import the patient and admin routers (package-relative)
from .routes import patient
from .routes import admin
from .routes import doctor
from .auth import router as auth_router

app = FastAPI()

# 👇 NEW: Connect the router to the app
app.include_router(patient.router, prefix="/patient", tags=["Patients"])
app.include_router(admin.router, prefix="/admin", tags=["Admin Dashboard"])
app.include_router(doctor.router, prefix="/doctor", tags=["Doctors"])
app.include_router(auth_router, prefix="/auth", tags=["Auth"])

# Allow browser-based frontends (vite/react dev server)
app.add_middleware(
    CORSMiddleware,
    # During development allow local frontends — switch to strict origins in production
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
# 👇 NEW: Verify DB connection on startup
@app.on_event("startup")
def startup_db_client():
    get_database()
    log_security_event("Database connection initialized.")


# Global exception handler to return JSON on server errors (helps frontend parse errors)
@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    log_security_event(f"Unhandled error: {exc}")
    return JSONResponse(status_code=500, content={"detail": str(exc)})

@app.get("/")
def read_root():
    log_security_event("Someone accessed the root page.")
    return {"message": "SecureKit Healthcare System is Running!"}

@app.get("/login")
def login_simulation():
    log_security_event("Login Attempt Detected!")
    return {"status": "Login page ready"}
