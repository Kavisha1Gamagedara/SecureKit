import pyotp
import qrcode
import io
import base64


def generate_secret():
    """Generates a random base32 secret key for the user."""
    return pyotp.random_base32()


def get_totp_uri(secret: str, user_email: str, issuer: str = "SecureKit"):
    """Generates the provisioning URI for authenticator apps."""
    return pyotp.totp.TOTP(secret).provisioning_uri(name=user_email, issuer_name=issuer)


def generate_qr_code(secret: str, user_email: str):
    """
    Generate a PNG QR code as a data URL (base64) that frontend can render in an <img>.
    """
    uri = get_totp_uri(secret, user_email)
    img = qrcode.make(uri)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    b = base64.b64encode(buf.getvalue()).decode("utf-8")
    return f"data:image/png;base64,{b}"


def verify_totp(secret: str, input_code: str):
    """Verify a 6-digit TOTP code against the provided secret."""
    try:
        totp = pyotp.TOTP(secret)
        return totp.verify(input_code)
    except Exception:
        return False
