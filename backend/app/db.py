# app/db.py
import logging
from importlib import import_module

from pathlib import Path
from dotenv import load_dotenv
from mysql import connector
from contextlib import contextmanager
from typing import Generator
from app.config.setting import settings
from pymongo import MongoClient as PyMongoClient

env_path = Path(__file__).resolve().parent.parent / ".env"
load_dotenv(env_path)

logger = logging.getLogger(__name__)

class MySQLClient:
    """MySQL connection manager"""
    def __init__(self):
        self.setting = settings.get_mysql_config()
        self.connection = connector.connect(
            host=self.setting['host'],
            port=self.setting['port'],
            user=self.setting['user'],
            password=self.setting['password'],
            database=self.setting['database']
        )

    @contextmanager #คือ with as โดยไม่ต้องเขียนเอง ตัว @contextmanager ทำหน้าที่ให้ function ด้านล่างนั้นเป็น context manager ที่สามารถใช้กับ with statement ได้
    def get_connection(self) -> Generator:
        """
        Context manager for MySQL connections
        
        Yields:
            MySQL connection object
            
        Raises:
            ConnectionError: If cannot connect to MySQL
        """
        connection = None
        try:
            connection = connector.connect(**self.setting)
            logger.info(f"Connected to MySQL: {self.setting['database']}")
            yield connection
            
        except connector.Error as e:
            logger.error(f"MySQL connection error: {e}")
            raise ConnectionError(f"Cannot connect to MySQL: {e}")
        finally:
            if connection and connection.is_connected():
                connection.close()
                logger.debug("MySQL connection closed")
                
    @contextmanager
    def get_cursor(self, dictionary=True) -> Generator:
        """
        Context manager for MySQL cursor
        
        Args:
            dictionary: Return rows as dictionaries (default: True)
            
        Yields:
            MySQL cursor object
        """
        connection = None
        cursor = None
        try:
            connection = connector.connect(**self.setting)
            cursor = connection.cursor(dictionary=dictionary)
            logger.debug("MySQL cursor created")
            yield cursor
            connection.commit()
            
        except connector.Error as e:
            if connection:
                connection.rollback()
            logger.error(f"MySQL cursor error: {e}")
            raise
        finally:
            if cursor:
                cursor.close()
            if connection and connection.is_connected():
                connection.close()
                logger.debug("MySQL cursor and connection closed")
    
    def close_connection(self):
        if self.connection.is_connected():
            self.connection.close()
            self.connection = None
            
class MongoClient:
    def __init__(self, keep_open: bool = False):
        # keep_open: reuse one thread-safe client (API server); otherwise close after each use.
        self.setting = settings.get_mongo_config()
        self.keep_open = keep_open
        self.client = None

    def connect(self):
        self.client = PyMongoClient(
            host=self.setting['host'],
            port=self.setting['port'],
            username=self.setting['user'],
            password=self.setting['password'],
            authSource=self.setting['database']
        )

    @contextmanager
    def get_database(self):
        if not self.client:
            self.connect()
        try:
            yield self.client[self.setting['database']]
        finally:
            if self.client and not self.keep_open:
                self.client.close()
                self.client = None
                
# Create singleton instances
mysql_client = MySQLClient()
mongo_client = MongoClient()