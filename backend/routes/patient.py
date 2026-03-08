# backend/routes/patient.py
from fastapi import APIRouter, HTTPException, Header, Request
from backend.database import get_database
from backend.schemas import PatientSignup
from backend.securekit.auth import hash_password, verify_password, create_token, verify_token
from backend.securekit.encryption import encrypt_text, decrypt_text
from backend.totp import generate_secret, generate_qr_code, verify_totp
import json
import inspect
from backend.securekit.logger import log_security_event
import uuid
import time
import datetime


def _require_email_from_bearer(authorization: str | None, request: Request) -> str:
	"""Extract and verify patient email from Authorization: Bearer <token>.

	In addition to standard signature/expiry checks, this enforces
	context-aware session binding by matching the client's IP and
	User-Agent against the values embedded in the token (if present).
	"""
	if not authorization:
		raise HTTPException(status_code=401, detail="Missing Authorization header")

	parts = authorization.split()
	if len(parts) != 2 or parts[0].lower() != 'bearer':
		raise HTTPException(status_code=401, detail="Invalid Authorization header")

	token = parts[1]
	client_ip = request.client.host if request and request.client else None
	user_agent = request.headers.get('user-agent') if request else None
	payload = verify_token(token, expected_ip=client_ip, expected_ua=user_agent)
	if not payload:
		raise HTTPException(status_code=401, detail="Invalid or expired token")

	email = (payload.get('email') or '').strip()
	if not email:
		raise HTTPException(status_code=401, detail="Invalid or expired token")
	return email


def _is_doctor_record(doc: dict | None) -> bool:
	if not doc:
		return False
	return (doc.get('role') == 'doctor')


def _normalize_scheduled_time(value: str | None) -> str:
	"""Normalize scheduled time string for equality comparisons.

	Frontend sends HTML datetime-local strings (e.g. 2026-01-24T10:00).
	Normalize to minute precision.
	"""
	text = (value or '').strip()
	if not text:
		return ''
	try:
		dt = datetime.datetime.fromisoformat(text)
		dt = dt.replace(second=0, microsecond=0)
		return dt.isoformat(timespec='minutes')
	except Exception:
		return text[:16]

# Rate-limiting / brute-force protection (in-memory, development only)
# Track failed login attempts per identifier (email). Structure:
# { key: {count: int, first_attempt: timestamp, blocked_until: timestamp or 0} }
_failed_attempts = {}
MAX_ATTEMPTS = 5
ATTEMPT_WINDOW = 15 * 60  # 15 minutes
BLOCK_DURATION = 15 * 60  # 15 minutes

def _is_blocked(key: str):
	entry = _failed_attempts.get(key)
	if not entry:
		return False
	blocked_until = entry.get('blocked_until', 0)
	if blocked_until and time.time() < blocked_until:
		return True
	# if window expired, reset
	first = entry.get('first_attempt', 0)
	if time.time() - first > ATTEMPT_WINDOW:
		_failed_attempts.pop(key, None)
		return False
	return False

def _register_failed_attempt(key: str):
	now = time.time()
	entry = _failed_attempts.get(key)
	if not entry:
		_failed_attempts[key] = {'count': 1, 'first_attempt': now, 'blocked_until': 0}
		return
	# if window expired, reset
	if now - entry.get('first_attempt', now) > ATTEMPT_WINDOW:
		_failed_attempts[key] = {'count': 1, 'first_attempt': now, 'blocked_until': 0}
		return
	entry['count'] = entry.get('count', 0) + 1
	if entry['count'] >= MAX_ATTEMPTS:
		entry['blocked_until'] = now + BLOCK_DURATION

def _reset_attempts(key: str):
	_failed_attempts.pop(key, None)

# Simple token header name for patient sessions: Authorization: Bearer <token>
AUTH_HEADER = "Authorization"

# Create a router (like express.Router())
router = APIRouter()

@router.post("/register")
def register_patient(patient: PatientSignup):
	db = get_database()
	# Basic email validation (development-safe). Replace with EmailStr in production.
	if "@" not in patient.email or patient.email.count("@") != 1 or patient.email.strip().endswith("@"):
		raise HTTPException(status_code=400, detail="Invalid email address")

	# Password strength enforcement (server-side)
	pw = patient.password or ''
	if len(pw) < 8 or pw.islower() or pw.isupper() or pw.isalnum():
		raise HTTPException(status_code=400, detail="Password too weak: require >=8 chars, mix of upper/lower/numbers/symbols")
    
	# 1. Check if email already exists
	if db["patients"].find_one({"email": patient.email}):
		raise HTTPException(status_code=400, detail="Email already registered")
    
	# 2. Encrypt the password (Security First!)
	secure_password = hash_password(patient.password)
    
	# 3. Prepare the data for MongoDB
	# generate a TOTP secret for the user and mark as not-yet-verified
	secret = generate_secret()
	new_patient = {
		"full_name": patient.full_name,
		"email": patient.email,
		"password": secure_password, # NEVER save plain text passwords
		"age": patient.age,
		# Encrypt sensitive health data at rest.
		"medical_history": encrypt_text(patient.medical_history),
		"role": "patient",
		"totp_secret": secret,
		"is_totp_verified": False
	}

	# 4. Save to Database
	db["patients"].insert_one(new_patient)

	# 5. Generate QR code for the authenticator app
	qr_data_url = generate_qr_code(secret, patient.email)

	# 6. Log the event
	log_security_event(f"New Patient Registered (TOTP created): {patient.email}")

	# 7. Return the QR code so frontend can show it to the user
	return {"message": "Patient created. Scan QR to enable 2FA.", "email": patient.email, "qr_code": qr_data_url}


@router.post('/verify-otp')
def verify_otp(payload: dict, request: Request):
	"""Verify the 6-digit TOTP code submitted by the user during registration.
	Expects JSON: {"email": "...", "code": "123456"}
	On success marks the user as verified and returns a session token.
	"""
	email = (payload.get('email') or '').strip()
	code = (payload.get('code') or '').strip()
	if not email or not code:
		raise HTTPException(status_code=400, detail="Email and code required")

	db = get_database()
	user = db['patients'].find_one({'email': email})
	if not user:
		raise HTTPException(status_code=404, detail="User not found")

	secret = user.get('totp_secret')
	if not secret:
		raise HTTPException(status_code=400, detail="2FA not configured for this user")

	if not verify_totp(secret, code):
		raise HTTPException(status_code=400, detail="Invalid 2FA code")

	# mark verified
	db['patients'].update_one({'email': email}, {'$set': {'is_totp_verified': True}})
	# Bind token to client context (IP + User-Agent)
	client_ip = request.client.host if request and request.client else None
	user_agent = request.headers.get('user-agent') if request else None
	extra_claims: dict = {}
	if client_ip:
		extra_claims['ip'] = client_ip
	if user_agent:
		extra_claims['ua'] = user_agent[:256]
	token = create_token(email, expires_in=60 * 60 * 24, extra_claims=extra_claims)
	log_security_event(f"Patient completed 2FA: {email}")
	return {"verified": True, "token": token}


@router.post("/login")
def patient_login(credentials: dict, request: Request):
	"""Login endpoint with optional 2FA.

	Step 1: email + password -> if user has verified TOTP configured, returns {"requires_2fa": True}.
	Step 2: email + password + code -> verifies TOTP and returns {"token": "..."} on success.
	"""
	# FastAPI will parse JSON body into a dict, but be defensive
	if not isinstance(credentials, dict):
		raise HTTPException(status_code=400, detail="Invalid request payload")

	email = credentials.get('email')
	password = credentials.get('password')
	code_raw = credentials.get('code')
	code = str(code_raw).strip() if code_raw is not None else ''
	if not email or not password:
		raise HTTPException(status_code=400, detail="Email and password required")

	# check if this identifier is currently blocked due to repeated failures
	key = email.lower()
	if _is_blocked(key):
		raise HTTPException(status_code=429, detail="Too many login attempts. Try again later.")

	db = get_database()
	user = db['patients'].find_one({'email': email})
	if not user:
		_register_failed_attempt(key)
		raise HTTPException(status_code=401, detail="Invalid credentials")

	stored = user.get('password')
	if not stored or not verify_password(stored, password):
		_register_failed_attempt(key)
		raise HTTPException(status_code=401, detail="Invalid credentials")

	# At this point, email and password are correct. If 2FA is enabled and verified
	# for this account, require a valid TOTP code before issuing a token.
	totp_secret = user.get('totp_secret')
	is_totp_verified = bool(user.get('is_totp_verified'))
	if totp_secret and is_totp_verified:
		# If no code supplied, tell the client that a second step is required.
		if not code:
			return {"requires_2fa": True}
		# Validate the TOTP code. A wrong code counts as a failed attempt.
		if not verify_totp(totp_secret, code):
			_register_failed_attempt(key)
			raise HTTPException(status_code=401, detail="Invalid 2FA code")

	# login successful (either 2FA not enabled or passed) -> reset failure counter
	_reset_attempts(key)

	# create a signed token (stateless) and bind to client context
	client_ip = request.client.host if request and request.client else None
	user_agent = request.headers.get('user-agent') if request else None
	extra_claims: dict = {}
	if client_ip:
		extra_claims['ip'] = client_ip
	if user_agent:
		extra_claims['ua'] = user_agent[:256]
	token = create_token(email, expires_in=60 * 60 * 24, extra_claims=extra_claims)
	log_security_event(f"Patient login: {email}")
	return {"token": token, "role": user.get("role", "patient")}



@router.get('/me')
def patient_me(authorization: str = Header(None), request: Request = None):
	"""Return the patient profile for the provided Bearer token."""
	email = _require_email_from_bearer(authorization, request)

	# get database and load user
	db = get_database()
	user = db['patients'].find_one({'email': email})
	if not user:
		raise HTTPException(status_code=404, detail="User not found")

	# Remove password before returning
	user_copy = dict(user)
	if 'password' in user_copy:
		user_copy.pop('password')
	# Decrypt sensitive fields only for the authenticated user.
	if 'medical_history' in user_copy:
		try:
			user_copy['medical_history'] = decrypt_text(user_copy.get('medical_history'))
		except Exception:
			# Fail closed: don't expose ciphertext parsing errors; return opaque value.
			user_copy['medical_history'] = ''
	# Remove or stringify MongoDB ObjectId which is not JSON serializable
	if '_id' in user_copy:
		try:
			user_copy.pop('_id')
		except Exception:
			user_copy.pop('_id', None)
	log_security_event(f"Patient accessed profile: {email}")
	return user_copy


@router.put('/me')
def update_patient_me(payload: dict, authorization: str = Header(None), request: Request = None):
	"""Update selected patient profile fields for the authenticated user.

	Allows changing non-sensitive demographics and medical history:
	- full_name
	- age
	- medical_history (stored encrypted at rest)
	"""
	email = _require_email_from_bearer(authorization, request)
	if not isinstance(payload, dict):
		raise HTTPException(status_code=400, detail="Invalid request payload")

	updates: dict = {}
	if 'full_name' in payload:
		full_name = str(payload.get('full_name') or '').strip()
		updates['full_name'] = full_name
	if 'age' in payload:
		age_val = payload.get('age')
		try:
			updates['age'] = int(age_val) if age_val is not None else None
		except Exception:
			raise HTTPException(status_code=400, detail="age must be a number")
	if 'medical_history' in payload:
		mh_raw = str(payload.get('medical_history') or '')
		updates['medical_history'] = encrypt_text(mh_raw)

	if not updates:
		raise HTTPException(status_code=400, detail="No updatable fields provided")

	db = get_database()
	res = db['patients'].update_one({'email': email}, {'$set': updates})
	if getattr(res, 'matched_count', 0) == 0:
		raise HTTPException(status_code=404, detail="User not found")

	log_security_event(f"Patient updated profile: {email}")
	# Return the fresh profile in the same shape as patient_me
	return patient_me(authorization, request)


@router.get('/doctors')
def list_doctors():
	"""Public list of doctors for appointment booking (no secrets)."""
	db = get_database()
	primary = list(db['patients'].find({'role': 'doctor'}, {'_id': 0, 'password': 0, 'totp_secret': 0}))
	legacy = list(db['doctors'].find({}, {'_id': 0, 'password': 0, 'totp_secret': 0}))

	seen = set()
	out = []
	for d in (primary + legacy):
		if not _is_doctor_record(d) and d.get('role') is not None:
			# ignore non-doctor records in unified collection
			continue
		status = (d.get('status') or '').strip().upper()
		# Only expose approved doctors. Backward compatible: missing status => approved.
		if status and status != 'APPROVED':
			continue
		email = (d.get('email') or '').strip().lower()
		if not email or email in seen:
			continue
		seen.add(email)
		full_name = (
			(d.get('full_name') or '').strip()
			or (d.get('name') or '').strip()
			or (d.get('doctor_name') or '').strip()
		)
		department = (
			(d.get('department') or '').strip()
			or (d.get('specialization') or '').strip()
			or (d.get('specialty') or '').strip()
			or 'General Medicine'
		)
		out.append({
			'email': d.get('email'),
			'full_name': full_name or d.get('email'),
			'license_id': d.get('license_id'),
			'department': department
		})

	return {'count': len(out), 'data': out}


@router.get('/appointments')
def list_my_appointments(authorization: str = Header(None), request: Request = None):
	patient_email = _require_email_from_bearer(authorization, request)
	db = get_database()
	rows = list(db['appointments'].find({'patient_email': patient_email}, {'_id': 0}))
	# Sort by scheduled_time if present (ISO string sorts lexicographically)
	rows.sort(key=lambda r: (r.get('scheduled_time') or ''), reverse=False)
	return {'count': len(rows), 'data': rows}


@router.post('/appointments')
def create_appointment(payload: dict, authorization: str = Header(None), request: Request = None):
	patient_email = _require_email_from_bearer(authorization, request)

	department = (payload.get('department') or '').strip()
	doctor_email = (payload.get('doctor_email') or '').strip()
	scheduled_time = _normalize_scheduled_time(payload.get('scheduled_time'))
	if not department or not doctor_email or not scheduled_time:
		raise HTTPException(status_code=400, detail='department, doctor_email, scheduled_time are required')

	db = get_database()
	# Ensure doctor exists
	doctor = db['patients'].find_one({'email': doctor_email, 'role': 'doctor'})
	if not doctor:
		doctor = db['doctors'].find_one({'email': doctor_email})
	if not doctor:
		raise HTTPException(status_code=404, detail='Doctor not found')
	status = (doctor.get('status') or '').strip().upper()
	if status and status != 'APPROVED':
		raise HTTPException(status_code=403, detail='Doctor not approved')

	appointment_id = uuid.uuid4().hex
	appointment_number = str(int(uuid.uuid4().int % 1_000_000)).zfill(6)
	row = {
		'appointment_id': appointment_id,
		'appointment_number': appointment_number,
		'patient_email': patient_email,
		'doctor_email': doctor_email,
		'department': department,
		'scheduled_time': scheduled_time,
		'check_in_time': None,
		'status': 'pending',
		'created_at': time.time(),
		'approved_at': None,
		'doctor_decision': None,
		'doctor_decision_at': None,
		'cancelled_at': None,
		'rejected_at': None,
		'rejection_reason': None,
		'rejected_by': None,
	}
	db['appointments'].insert_one(row)
	# Remove _id before returning (not JSON serializable)
	row.pop('_id', None)
	log_security_event(f"Appointment created: {appointment_id} patient={patient_email} doctor={doctor_email}")
	return row


@router.put('/appointments/{appointment_id}')
def update_appointment(appointment_id: str, payload: dict, authorization: str = Header(None), request: Request = None):
	"""Allow patient to edit a pending appointment (time/doctor/department)."""
	patient_email = _require_email_from_bearer(authorization, request)
	if not isinstance(payload, dict):
		raise HTTPException(status_code=400, detail='Invalid request payload')

	department = (payload.get('department') or '').strip()
	doctor_email = (payload.get('doctor_email') or '').strip()
	scheduled_time = _normalize_scheduled_time(payload.get('scheduled_time'))
	if not department or not doctor_email or not scheduled_time:
		raise HTTPException(status_code=400, detail='department, doctor_email, scheduled_time are required')

	db = get_database()
	row = db['appointments'].find_one({'appointment_id': appointment_id, 'patient_email': patient_email})
	if not row:
		raise HTTPException(status_code=404, detail='Appointment not found')
	if (row.get('status') or 'pending') != 'pending':
		raise HTTPException(status_code=400, detail='Only pending appointments can be edited')

	# Ensure doctor exists and is approved
	doctor = db['patients'].find_one({'email': doctor_email, 'role': 'doctor'})
	if not doctor:
		doctor = db['doctors'].find_one({'email': doctor_email})
	if not doctor:
		raise HTTPException(status_code=404, detail='Doctor not found')
	status = (doctor.get('status') or '').strip().upper()
	if status and status != 'APPROVED':
		raise HTTPException(status_code=403, detail='Doctor not approved')

	res = db['appointments'].update_one(
		{'appointment_id': appointment_id, 'patient_email': patient_email},
		{'$set': {
			'department': department,
			'doctor_email': doctor_email,
			'scheduled_time': scheduled_time,
		}}
	)
	if getattr(res, 'matched_count', 0) == 0:
		raise HTTPException(status_code=404, detail='Appointment not found')

	log_security_event(f"Appointment updated: {appointment_id} patient={patient_email} doctor={doctor_email}")
	return get_my_appointment(appointment_id, authorization, request)


@router.get('/appointments/{appointment_id}')
def get_my_appointment(appointment_id: str, authorization: str = Header(None), request: Request = None):
	patient_email = _require_email_from_bearer(authorization, request)
	db = get_database()
	row = db['appointments'].find_one({'appointment_id': appointment_id, 'patient_email': patient_email})
	if not row:
		raise HTTPException(status_code=404, detail='Appointment not found')
	copy = dict(row)
	copy.pop('_id', None)
	return copy


@router.put('/appointments/{appointment_id}/check-in')
def check_in_for_appointment(appointment_id: str, authorization: str = Header(None), request: Request = None):
	patient_email = _require_email_from_bearer(authorization, request)
	db = get_database()
	# Only allow patient to check in for their own appointment.
	row = db['appointments'].find_one({'appointment_id': appointment_id, 'patient_email': patient_email})
	if not row:
		raise HTTPException(status_code=404, detail='Appointment not found')

	status = row.get('status') or 'pending'
	if status not in ('accepted', 'checked_in'):
		raise HTTPException(status_code=400, detail='Appointment is not confirmed yet')

	check_in_time = time.time()
	res = db['appointments'].update_one({'appointment_id': appointment_id, 'patient_email': patient_email}, {'$set': {'check_in_time': check_in_time, 'status': 'checked_in'}})
	matched = getattr(res, 'matched_count', 0)
	if matched == 0:
		raise HTTPException(status_code=404, detail='Appointment not found')
	log_security_event(f"Appointment check-in: {appointment_id} patient={patient_email}")
	return {'appointment_id': appointment_id, 'check_in_time': check_in_time, 'status': 'checked_in'}


@router.put('/appointments/{appointment_id}/cancel')
def cancel_appointment(appointment_id: str, authorization: str = Header(None), request: Request = None):
	"""Patient can cancel ONLY while the appointment is still pending (before admin approval)."""
	patient_email = _require_email_from_bearer(authorization, request)
	db = get_database()
	row = db['appointments'].find_one({'appointment_id': appointment_id, 'patient_email': patient_email})
	if not row:
		raise HTTPException(status_code=404, detail='Appointment not found')

	if (row.get('status') or 'pending') != 'pending':
		raise HTTPException(status_code=400, detail='Cannot cancel after approval')

	cancelled_at = time.time()
	res = db['appointments'].update_one(
		{'appointment_id': appointment_id, 'patient_email': patient_email},
		{'$set': {'status': 'cancelled', 'cancelled_at': cancelled_at}}
	)
	if getattr(res, 'matched_count', 0) == 0:
		raise HTTPException(status_code=404, detail='Appointment not found')
	log_security_event(f"Appointment cancelled: {appointment_id} patient={patient_email}")
	return {'appointment_id': appointment_id, 'status': 'cancelled', 'cancelled_at': cancelled_at}

