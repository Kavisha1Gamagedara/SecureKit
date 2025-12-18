# backend/database.py
from pymongo import MongoClient
from pymongo.errors import ConnectionFailure

# 1. Connection String (Like process.env.MONGO_URI)
# If you are using MongoDB Atlas, replace this string with your cloud URL.
MONGO_URI = "mongodb+srv://security:4513@securekit.efthzk1.mongodb.net/"

try:
    # 2. Create the Client (Like mongoose.connect)
    client = MongoClient(MONGO_URI, serverSelectionTimeoutMS=5000)
    
    # 3. Create/Select the Database
    db = client["secure_health_db"]
    
    # 4. Test the connection immediately
    client.admin.command('ping')
    print("✅ MONGODB CONNECTION: SUCCESSFUL")

except ConnectionFailure:
    print("❌ MONGODB CONNECTION: FAILED (Check if MongoDB is running)")

# Export the database so other files can use it
def get_database():
    return db
