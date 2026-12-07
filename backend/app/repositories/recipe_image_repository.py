"""Menu images of recipe versions in MongoDB GridFS (bucket `recipe_images`, one file per version).

Files are linked by metadata.versionId (recipe_versions.id); replacing an image deletes the old file.
"""

from datetime import timezone

from gridfs import GridFSBucket
from pymongo import DESCENDING

from app.db import mongo_client

BUCKET = "recipe_images"


class RecipeImageRepository:
    def __init__(self, client=None):
        self.mongo_client = client or mongo_client

    @staticmethod
    def _files(db):
        files = db[f"{BUCKET}.files"]
        files.create_index("metadata.versionId", name="recipe_image_version")
        return files

    @staticmethod
    def _info(doc: dict) -> dict:
        meta = doc.get("metadata") or {}
        return {"id": str(doc["_id"]), "content_type": meta.get("contentType"), "size": doc["length"],
                "uploaded_at": doc["uploadDate"].replace(tzinfo=timezone.utc),
                "uploaded_by": meta.get("uploadedBy")}

    def _latest(self, db, version_id: int) -> dict | None:
        return self._files(db).find_one({"metadata.versionId": version_id}, sort=[("uploadDate", DESCENDING)])

    def find(self, version_id: int) -> dict | None:
        with self.mongo_client.get_database() as db:
            doc = self._latest(db, version_id)
            return self._info(doc) if doc else None

    def read(self, version_id: int) -> tuple[bytes, dict] | None:
        with self.mongo_client.get_database() as db:
            doc = self._latest(db, version_id)
            if doc is None:
                return None
            return GridFSBucket(db, BUCKET).open_download_stream(doc["_id"]).read(), self._info(doc)

    def replace(self, version_id: int, content: bytes, content_type: str, filename: str, uploaded_by: str) -> dict:
        with self.mongo_client.get_database() as db:
            bucket = GridFSBucket(db, BUCKET)
            new_id = bucket.upload_from_stream(filename, content, metadata={
                "versionId": version_id, "contentType": content_type, "uploadedBy": uploaded_by})
            for doc in self._files(db).find({"metadata.versionId": version_id, "_id": {"$ne": new_id}}, {"_id": 1}):
                bucket.delete(doc["_id"])
            return self._info(self._files(db).find_one({"_id": new_id}))

    def delete(self, version_id: int) -> bool:
        with self.mongo_client.get_database() as db:
            bucket = GridFSBucket(db, BUCKET)
            ids = [doc["_id"] for doc in self._files(db).find({"metadata.versionId": version_id}, {"_id": 1})]
            for file_id in ids:
                bucket.delete(file_id)
            return bool(ids)

    def copy(self, from_version_id: int, to_version_id: int, uploaded_by: str) -> dict | None:
        found = self.read(from_version_id)
        if found is None:
            return None
        content, info = found
        return self.replace(to_version_id, content, info["content_type"], f"version-{to_version_id}", uploaded_by)
