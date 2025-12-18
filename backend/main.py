# backend/main.py
from fastapi import FastAPI
from backend.securekit.logger import log_security_event

# 👇 NEW: Import the database connection to run the check
from backend.database import get_database 

app = FastAPI()

# 👇 NEW: Verify DB connection on startup
@app.on_event("startup")
def startup_db_client():
    get_database()
    log_security_event("Database connection initialized.")

@app.get("/")
def read_root():
    log_security_event("Someone accessed the root page.")
    return {"message": "SecureKit Healthcare System is Running!"}

@app.get("/login")
def login_simulation():
    log_security_event("Login Attempt Detected!")
    return {"status": "Login page ready"}
