from fastapi import APIRouter, Header, HTTPException, Query, Request
import time

from backend.database import get_database
from backend.schemas import DoctorSignup
from backend.securekit.auth import create_token, hash_password, verify_password, verify_token
from backend.securekit.encryption import decrypt_text, encrypt_text
from backend.securekit.logger import log_security_event


router = APIRouter()


def _is_doctor_approved(doc: dict | None) -> bool:
	"""Return True if doctor record is approved.

	Backward compatible: older records without 'status' are treated as approved.
	"""
	if not doc:
		return False
	status = (doc.get("status") or "").strip().upper()
	if not status:
		return True
	return status == "APPROVED"


def _is_patient_record(doc: dict | None) -> bool:
	if not doc:
		return False
	role = doc.get("role")
	# Older records may not have an explicit role; treat as patient by default.
	return role is None or role == "patient"


def _is_patient_assigned_to_doctor(patient: dict, doctor_email: str) -> bool:
	# Support either a single assignment field or a list field.
	assigned_single = (patient.get("assigned_doctor_email") or "").strip().lower()
	if assigned_single and assigned_single == doctor_email.strip().lower():
		return True
	assigned_list = patient.get("assigned_doctors")
	if isinstance(assigned_list, list):
		return doctor_email.strip().lower() in {str(x).strip().lower() for x in assigned_list}
	return False


def _require_doctor_email_from_bearer(authorization: str | None, request: Request) -> str:
	if not authorization:
		raise HTTPException(status_code=401, detail="Missing Authorization header")

	parts = authorization.split()
	if len(parts) != 2 or parts[0].lower() != "bearer":
		raise HTTPException(status_code=401, detail="Invalid Authorization header")

	client_ip = request.client.host if request and request.client else None
	user_agent = request.headers.get('user-agent') if request else None
	payload = verify_token(parts[1], expected_ip=client_ip, expected_ua=user_agent)
	if not payload:
		raise HTTPException(status_code=401, detail="Invalid or expired token")
	email = payload.get("email")
	if not email:
		raise HTTPException(status_code=401, detail="Invalid or expired token")

	# ensure token belongs to a doctor account
	db = get_database()
	# Prefer unified user store (patients collection with role='doctor').
	# Fall back to legacy 'doctors' collection for previously created records.
	doctor = db["patients"].find_one({"email": email, "role": "doctor"})
	if not doctor:
		doctor = db["doctors"].find_one({"email": email})
	if not doctor:
		raise HTTPException(status_code=403, detail="Doctor account not found")
	if not _is_doctor_approved(doctor):
		raise HTTPException(status_code=403, detail="Doctor account pending approval")
	return email


@router.post("/register")
def register_doctor(doctor: DoctorSignup):
	db = get_database()

	# Basic email validation (development-safe)
	if "@" not in doctor.email or doctor.email.count("@") != 1 or doctor.email.strip().endswith("@"): 
		raise HTTPException(status_code=400, detail="Invalid email address")

	# Password strength enforcement (server-side)
	pw = doctor.password or ""
	if len(pw) < 8 or pw.islower() or pw.isupper() or pw.isalnum():
		raise HTTPException(status_code=400, detail="Password too weak: require >=8 chars, mix of upper/lower/numbers/symbols")

	# email should be unique across all roles and applications
	if (
		db["patients"].find_one({"email": doctor.email})
		or db["doctors"].find_one({"email": doctor.email})
		or db["doctor_applications"].find_one({"email": doctor.email})
	):
		raise HTTPException(status_code=400, detail="Email already registered")

	secure_password = hash_password(doctor.password)
	new_app = {
		"full_name": doctor.full_name,
		"email": doctor.email,
		"password": secure_password,
		"license_id": doctor.license_id,
		"department": getattr(doctor, "department", None) or "General Medicine",
		"role": "doctor",
		"status": "PENDING_APPROVAL",
		"created_at": time.time(),
	}

	# Store as an application; admin approval is required before creating a doctor account.
	db["doctor_applications"].insert_one(new_app)
	log_security_event(f"New Doctor Application Submitted: {doctor.email}")
	return {"message": "Application submitted. Pending admin approval.", "email": doctor.email, "status": "PENDING_APPROVAL"}


@router.post("/login")
def doctor_login(credentials: dict, request: Request):
	email = (credentials.get("email") or "").strip()
	password = credentials.get("password")
	if not email or not password:
		raise HTTPException(status_code=400, detail="Email and password required")

	db = get_database()
	user = db["patients"].find_one({"email": email, "role": "doctor"})
	if not user:
		user = db["doctors"].find_one({"email": email})
	if not user:
		raise HTTPException(status_code=401, detail="Invalid credentials")

	if not _is_doctor_approved(user):
		raise HTTPException(status_code=403, detail="Doctor account pending approval")

	stored = user.get("password")
	if not stored or not verify_password(stored, password):
		raise HTTPException(status_code=401, detail="Invalid credentials")

	# Bind token to client context (IP + User-Agent)
	client_ip = request.client.host if request and request.client else None
	user_agent = request.headers.get('user-agent') if request else None
	extra_claims: dict = {}
	if client_ip:
		extra_claims['ip'] = client_ip
	if user_agent:
		extra_claims['ua'] = user_agent[:256]
	token = create_token(email, expires_in=60 * 60 * 24, extra_claims=extra_claims)
	log_security_event(f"Doctor login: {email}")
	return {"token": token}


@router.get("/me")
def doctor_me(authorization: str = Header(None), request: Request = None):
	email = _require_doctor_email_from_bearer(authorization, request)
	db = get_database()
	doc = db["patients"].find_one({"email": email, "role": "doctor"})
	if not doc:
		doc = db["doctors"].find_one({"email": email})
	if not doc:
		raise HTTPException(status_code=404, detail="Doctor not found")

	copy = dict(doc)
	copy.pop("password", None)
	copy.pop("_id", None)
	log_security_event(f"Doctor accessed profile: {email}")
	return copy


@router.put("/me")
def update_doctor_me(payload: dict, authorization: str = Header(None), request: Request = None):
	"""Update selected fields for the authenticated doctor profile.

	Allows updating:
	- full_name
	- license_id
	- department
	"""
	if not isinstance(payload, dict):
		raise HTTPException(status_code=400, detail="Invalid request payload")

	email = _require_doctor_email_from_bearer(authorization, request)
	updates: dict = {}

	if 'full_name' in payload:
		updates['full_name'] = str(payload.get('full_name') or '').strip()
	if 'license_id' in payload:
		updates['license_id'] = str(payload.get('license_id') or '').strip()
	if 'department' in payload:
		updates['department'] = str(payload.get('department') or '').strip() or "General Medicine"

	if not updates:
		raise HTTPException(status_code=400, detail="No updatable fields provided")

	db = get_database()
	# Prefer unified patients store; fall back to legacy doctors collection.
	res = db["patients"].update_one({"email": email, "role": "doctor"}, {"$set": updates})
	if getattr(res, "matched_count", 0) == 0:
		res2 = db["doctors"].update_one({"email": email}, {"$set": updates})
		if getattr(res2, "matched_count", 0) == 0:
			raise HTTPException(status_code=404, detail="Doctor not found")

	log_security_event(f"Doctor updated profile: {email}")
	return doctor_me(authorization, request)


@router.get("/patients")
def doctor_patients(authorization: str = Header(None), request: Request = None):
	doctor_email = _require_doctor_email_from_bearer(authorization, request)
	db = get_database()
	# Exclude sensitive fields and filter to ONLY patients assigned to this doctor.
	patients = list(db["patients"].find({}, {"_id": 0, "password": 0, "totp_secret": 0}))
	patients = [p for p in patients if _is_patient_record(p) and _is_patient_assigned_to_doctor(p, doctor_email)]
	# Decrypt sensitive health data for the assigned doctor.
	for p in patients:
		if 'medical_history' in p:
			try:
				p['medical_history'] = decrypt_text(p.get('medical_history'))
			except Exception:
				p['medical_history'] = ''
	log_security_event(f"Doctor {doctor_email} fetched assigned patient list (count={len(patients)})")
	return {"count": len(patients), "data": patients}


@router.get("/patients/{patient_email}")
def doctor_patient_detail(patient_email: str, authorization: str = Header(None), request: Request = None):
	doctor_email = _require_doctor_email_from_bearer(authorization, request)
	db = get_database()
	patient = db["patients"].find_one({"email": patient_email})
	if not _is_patient_record(patient):
		raise HTTPException(status_code=404, detail="Patient not found")
	if not _is_patient_assigned_to_doctor(patient, doctor_email):
		# Do not leak patient existence to other doctors.
		raise HTTPException(status_code=404, detail="Patient not found")
	copy = dict(patient)
	copy.pop("password", None)
	copy.pop("totp_secret", None)
	copy.pop("_id", None)
	if 'medical_history' in copy:
		try:
			copy['medical_history'] = decrypt_text(copy.get('medical_history'))
		except Exception:
			copy['medical_history'] = ''
	return copy


@router.put("/patients/{patient_email}/medical-history")
def update_patient_medical_history(patient_email: str, payload: dict, authorization: str = Header(None), request: Request = None):
	doctor_email = _require_doctor_email_from_bearer(authorization, request)
	new_history = payload.get("medical_history")
	if new_history is None:
		raise HTTPException(status_code=400, detail="medical_history is required")

	db = get_database()
	patient = db["patients"].find_one({"email": patient_email})
	if not _is_patient_record(patient):
		raise HTTPException(status_code=404, detail="Patient not found")
	if not _is_patient_assigned_to_doctor(patient, doctor_email):
		# Do not leak patient existence to other doctors.
		raise HTTPException(status_code=404, detail="Patient not found")
	res = db["patients"].update_one({"email": patient_email}, {"$set": {"medical_history": encrypt_text(str(new_history))}})
	matched = getattr(res, "matched_count", 0)
	if matched == 0:
		raise HTTPException(status_code=404, detail="Patient not found")
	log_security_event(f"Doctor {doctor_email} updated medical history for patient {patient_email}")
	return {"updated": True}


@router.get('/appointments')
def doctor_list_appointments(
	authorization: str = Header(None),
	status: str | None = Query(default=None, description="Filter by status (approved/accepted/rejected/etc)"),
	request: Request = None,
):
	"""List appointments assigned to the logged-in doctor."""
	doctor_email = _require_doctor_email_from_bearer(authorization, request)
	db = get_database()
	query = {'doctor_email': doctor_email}
	rows = list(db['appointments'].find(query, {'_id': 0}))
	if status:
		rows = [r for r in rows if (r.get('status') or 'pending') == status]
	# Sort by scheduled_time (ISO string)
	rows.sort(key=lambda r: (r.get('scheduled_time') or ''), reverse=False)
	return {'count': len(rows), 'data': rows}


@router.put('/appointments/{appointment_id}/decision')
def doctor_decide_appointment(appointment_id: str, payload: dict, authorization: str = Header(None), request: Request = None):
	"""Doctor accepts or rejects an admin-approved appointment.

	Body: {"decision": "accept" | "reject"}
	"""
	doctor_email = _require_doctor_email_from_bearer(authorization, request)
	decision = (payload.get('decision') or '').strip().lower()
	if decision not in ('accept', 'reject'):
		raise HTTPException(status_code=400, detail='decision must be accept or reject')

	db = get_database()
	row = db['appointments'].find_one({'appointment_id': appointment_id, 'doctor_email': doctor_email})
	if not row:
		raise HTTPException(status_code=404, detail='Appointment not found')

	if (row.get('status') or 'pending') != 'approved':
		raise HTTPException(status_code=400, detail='Only approved appointments can be decided')

	new_status = 'accepted' if decision == 'accept' else 'rejected'
	res = db['appointments'].update_one(
		{'appointment_id': appointment_id, 'doctor_email': doctor_email},
		{'$set': {
			'status': new_status,
			'doctor_decision': decision,
			'doctor_decision_at': time.time(),
		}}
	)
	if getattr(res, 'matched_count', 0) == 0:
		raise HTTPException(status_code=404, detail='Appointment not found')
	log_security_event(f"Doctor {doctor_email} {decision}ed appointment {appointment_id}")
	return {'appointment_id': appointment_id, 'status': new_status, 'doctor_decision': decision}
