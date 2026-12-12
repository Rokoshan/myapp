"""
Application Settings and Configuration
Centralized configuration management for the application
"""
import os
from pathlib import Path
from dotenv import load_dotenv

_backend_dir = Path(__file__).resolve().parent.parent.parent
# backend/.env takes precedence; fall back to the repo-root .env shared with docker-compose.
for env_path in (_backend_dir / ".env", _backend_dir.parent / ".env"):
    if env_path.is_file():
        load_dotenv(env_path)

class Settings:
    """Application settings"""
    #MongoDB settings
    MONGO_HOST = os.environ.get("MONGO_HOST", "127.0.0.1")
    MONGO_PORT = int(os.environ.get("MONGO_PORT", 28017))
    MONGO_USER = os.environ.get("MONGO_USER", "haveazeed_app")
    MONGO_PASSWORD = os.environ.get("MONGO_APP_PASSWORD")
    MONGO_DATABASE = os.environ.get("MONGO_DATABASE", 'haveazeed')

    @classmethod
    def get_mongo_config(cls) -> dict:
        """Get MongoDB configuration as dictionary"""
        return {
            'host': cls.MONGO_HOST,
            'port': cls.MONGO_PORT,
            'user': cls.MONGO_USER,
            'password': cls.MONGO_PASSWORD,
            'database': cls.MONGO_DATABASE
        }
    
    #MySQL settings
    MYSQL_HOST = os.environ.get("MYSQL_HOST", "127.0.0.1")
    MYSQL_PORT = int(os.environ.get("MYSQL_PORT", 4406))
    MYSQL_USER = os.environ["MYSQL_USER"]
    MYSQL_PASSWORD = os.environ["MYSQL_PASSWORD"]
    MYSQL_DATABASE = os.environ["MYSQL_DATABASE"]
    
    @classmethod
    def get_mysql_config(cls) -> dict:
        """Get MySQL configuration as dictionary"""
        return {
            'host': cls.MYSQL_HOST,
            'port': cls.MYSQL_PORT,
            'user': cls.MYSQL_USER,
            'password': cls.MYSQL_PASSWORD,
            'database': cls.MYSQL_DATABASE
        }
    
    @classmethod
    def create_mysql_connection_string(cls) -> str:
        """Create MySQL connection string"""
        return f"mysql+pymysql://{cls.MYSQL_USER}:{cls.MYSQL_PASSWORD}@{cls.MYSQL_HOST}:{cls.MYSQL_PORT}/{cls.MYSQL_DATABASE}"
    
# Create singleton instance
settings = Settings()