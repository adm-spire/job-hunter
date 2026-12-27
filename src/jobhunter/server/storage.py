from __future__ import annotations

from pathlib import Path

from .config import Settings


class ResumeStorage:
    """Resume bytes storage: local filesystem by default, Azure Blob if configured."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self._container = None
        if settings.azure_storage_connection_string:
            try:
                from azure.storage.blob import BlobServiceClient

                service = BlobServiceClient.from_connection_string(
                    settings.azure_storage_connection_string
                )
                self._container = service.get_container_client(settings.blob_container)
                try:
                    self._container.create_container()
                except Exception:  # noqa: BLE001 - already exists
                    pass
            except Exception:  # noqa: BLE001
                self._container = None
        if self._container is None:
            self._root = Path(settings.storage_dir).resolve()
            self._root.mkdir(parents=True, exist_ok=True)

    def save(self, key: str, data: bytes) -> None:
        if self._container is not None:
            self._container.upload_blob(name=key, data=data, overwrite=True)
            return
        path = self._root / key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def load(self, key: str) -> bytes:
        if self._container is not None:
            return self._container.download_blob(key).readall()
        return (self._root / key).read_bytes()

    def delete(self, key: str) -> None:
        if self._container is not None:
            try:
                self._container.delete_blob(key)
            except Exception:  # noqa: BLE001
                pass
            return
        path = self._root / key
        try:
            path.unlink()
        except FileNotFoundError:
            pass
