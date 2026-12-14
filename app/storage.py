import json
import mimetypes
import os
import urllib.error
import urllib.parse
import urllib.request

from django.conf import settings
from django.core.files.base import ContentFile
from django.core.files.storage import FileSystemStorage
from django.utils.deconstruct import deconstructible


@deconstructible
class DatabaseMediaStorage(FileSystemStorage):
    """
    Storage hybrid untuk media Losari Computer:
    1. Jika SUPABASE_URL dan SUPABASE_SERVICE_ROLE_KEY tersedia:
       - Upload file langsung ke Supabase Storage bucket (default: 'Media').
       - url() mengembalikan URL CDN publik Supabase secara instan (tanpa query DB / serverless).
    2. Jika belum dikonfigurasi (fallback):
       - Di komputer lokal: simpan ke disk lokal (MEDIA_ROOT).
       - Di environment read-only (seperti Vercel): simpan ke tabel database MediaFile.
    """

    REQUEST_TIMEOUT = 30
    CACHE_CONTROL_SECONDS = "86400"

    def _clean_name(self, name):
        return str(name).replace("\\", "/").lstrip("/")

    def _supabase_url(self):
        return (
            getattr(settings, "SUPABASE_URL", "") or os.getenv("SUPABASE_URL", "")
        ).strip().rstrip("/")

    def _supabase_key(self):
        return (
            getattr(settings, "SUPABASE_SERVICE_ROLE_KEY", "")
            or os.getenv("SUPABASE_SERVICE_ROLE_KEY", "")
        ).strip()

    def _bucket_name(self):
        return (
            getattr(settings, "SUPABASE_STORAGE_BUCKET", "")
            or os.getenv("SUPABASE_STORAGE_BUCKET", "")
            or "Media"
        ).strip() or "Media"

    def is_supabase_enabled(self):
        return bool(self._supabase_url() and self._supabase_key())

    def _encode_path(self, clean_name):
        return urllib.parse.quote(clean_name, safe="/")

    def _auth_headers(self, extra=None):
        key = self._supabase_key()
        headers = {
            "apikey": key,
            "Authorization": f"Bearer {key}",
        }
        if extra:
            headers.update(extra)
        return headers

    def _object_api_url(self, clean_name):
        return (
            f"{self._supabase_url()}/storage/v1/object/"
            f"{urllib.parse.quote(self._bucket_name(), safe='')}/"
            f"{self._encode_path(clean_name)}"
        )

    def _authenticated_object_url(self, clean_name):
        return (
            f"{self._supabase_url()}/storage/v1/object/authenticated/"
            f"{urllib.parse.quote(self._bucket_name(), safe='')}/"
            f"{self._encode_path(clean_name)}"
        )

    def _public_object_url(self, clean_name):
        return (
            f"{self._supabase_url()}/storage/v1/object/public/"
            f"{urllib.parse.quote(self._bucket_name(), safe='')}/"
            f"{self._encode_path(clean_name)}"
        )

    def _guess_mime_type(self, clean_name, content=None):
        mime_type, _ = mimetypes.guess_type(clean_name)
        if not mime_type and content is not None:
            mime_type = getattr(content, "content_type", None)
        return mime_type or "application/octet-stream"

    def _upload_to_supabase(self, clean_name, data, content_type):
        req = urllib.request.Request(
            self._object_api_url(clean_name),
            data=data,
            method="POST",
            headers=self._auth_headers(
                {
                    "Content-Type": content_type,
                    "x-upsert": "true",
                    "cache-control": self.CACHE_CONTROL_SECONDS,
                }
            ),
        )
        try:
            with urllib.request.urlopen(req, timeout=self.REQUEST_TIMEOUT) as resp:
                resp.read()
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="ignore")
            raise RuntimeError(
                f"Gagal mengunggah '{clean_name}' ke Supabase Storage "
                f"(HTTP {exc.code}): {detail}"
            ) from exc
        return clean_name

    def _save(self, name, content):
        clean_name = self._clean_name(name)

        if self.is_supabase_enabled():
            content.seek(0)
            data = content.read()
            content_type = self._guess_mime_type(clean_name, content)
            return self._upload_to_supabase(clean_name, data, content_type)

        if os.getenv("VERCEL"):
            return self._save_to_database(clean_name, content)

        try:
            return super()._save(clean_name, content)
        except (OSError, PermissionError):
            return self._save_to_database(clean_name, content)

    def _save_to_database(self, clean_name, content):
        from app.models import MediaFile

        content.seek(0)
        data = content.read()
        mime_type = self._guess_mime_type(clean_name, content)

        MediaFile.objects.update_or_create(
            name=clean_name,
            defaults={
                "data": data,
                "content_type": mime_type,
                "size": len(data),
            },
        )
        return clean_name

    def _supabase_head(self, clean_name):
        req = urllib.request.Request(
            self._authenticated_object_url(clean_name),
            method="HEAD",
            headers=self._auth_headers(),
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.headers
        except urllib.error.HTTPError as exc:
            if exc.code in (400, 404):
                return None
            return None
        except OSError:
            return None

    def exists(self, name):
        clean_name = self._clean_name(name)
        if not clean_name:
            return False

        if self.is_supabase_enabled():
            return self._supabase_head(clean_name) is not None

        if super().exists(clean_name):
            return True
        try:
            from app.models import MediaFile
            return MediaFile.objects.filter(name=clean_name).exists()
        except Exception:
            return False

    def _open(self, name, mode="rb"):
        clean_name = self._clean_name(name)

        if self.is_supabase_enabled():
            req = urllib.request.Request(
                self._authenticated_object_url(clean_name),
                method="GET",
                headers=self._auth_headers(),
            )
            try:
                with urllib.request.urlopen(req, timeout=self.REQUEST_TIMEOUT) as resp:
                    return ContentFile(resp.read(), name=clean_name)
            except urllib.error.HTTPError as exc:
                if exc.code not in (400, 404):
                    raise
            except OSError:
                pass

        if super().exists(clean_name):
            try:
                return super()._open(clean_name, mode)
            except (OSError, PermissionError):
                pass
        from app.models import MediaFile
        media_obj = MediaFile.objects.filter(name=clean_name).first()
        if media_obj:
            return ContentFile(bytes(media_obj.data), name=clean_name)
        return super()._open(clean_name, mode)

    def size(self, name):
        clean_name = self._clean_name(name)

        if self.is_supabase_enabled():
            headers = self._supabase_head(clean_name)
            if headers is not None:
                try:
                    return int(headers.get("Content-Length", 0))
                except (TypeError, ValueError):
                    return 0

        if super().exists(clean_name):
            try:
                return super().size(clean_name)
            except (OSError, PermissionError):
                pass
        from app.models import MediaFile
        media_obj = MediaFile.objects.filter(name=clean_name).first()
        if media_obj:
            return media_obj.size
        return 0

    def delete(self, name):
        clean_name = self._clean_name(name)
        if not clean_name:
            return

        if self.is_supabase_enabled():
            payload = json.dumps({"prefixes": [clean_name]}).encode("utf-8")
            req = urllib.request.Request(
                f"{self._supabase_url()}/storage/v1/object/{urllib.parse.quote(self._bucket_name(), safe='')}",
                data=payload,
                method="DELETE",
                headers=self._auth_headers({"Content-Type": "application/json"}),
            )
            try:
                with urllib.request.urlopen(req, timeout=15) as resp:
                    resp.read()
            except (urllib.error.HTTPError, OSError):
                pass

        try:
            super().delete(clean_name)
        except (OSError, PermissionError):
            pass
        try:
            from app.models import MediaFile
            MediaFile.objects.filter(name=clean_name).delete()
        except Exception:
            pass

    def url(self, name):
        if not name:
            return ""
        clean_name = self._clean_name(name)
        if clean_name.startswith(("http://", "https://")):
            return clean_name
        if self.is_supabase_enabled():
            return self._public_object_url(clean_name)
        media_url = getattr(settings, "MEDIA_URL", "/media/")
        if not media_url.endswith("/"):
            media_url += "/"
        return f"{media_url}{clean_name}"


SupabaseMediaStorage = DatabaseMediaStorage
