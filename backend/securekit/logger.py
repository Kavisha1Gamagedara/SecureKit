# backend/securekit/logger.py
import logging

# Configure logging to write to a file called "security.log"
logging.basicConfig(filename="security.log", level=logging.INFO)

def log_security_event(event_message: str):
    print(f"🔒 SECUREKIT ALERT: {event_message}") # Show in terminal
    logging.info(event_message)                  # Save to file