from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from app.models import MediaFile
from app.storage import DatabaseMediaStorage


class Command(BaseCommand):
    help = "Migrasi seluruh file media dari disk lokal (MEDIA_ROOT) dan tabel MediaFile ke Supabase Storage."

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Hanya tampilkan daftar file yang akan diunggah tanpa benar-benar mengunggah.",
        )
        parser.add_argument(
            "--skip-existing",
            action="store_true",
            help="Lewati file yang sudah ada di bucket Supabase Storage.",
        )

    def handle(self, *args, **options):
        storage = DatabaseMediaStorage()
        if not storage.is_supabase_enabled():
            raise CommandError(
                "SUPABASE_URL dan SUPABASE_SERVICE_ROLE_KEY belum dikonfigurasi di environment/.env."
            )

        dry_run = options["dry_run"]
        skip_existing = options["skip_existing"]
        bucket = storage._bucket_name()

        self.stdout.write(
            self.style.NOTICE(
                f"Target Supabase Storage: {storage._supabase_url()} (bucket: {bucket})"
            )
        )

        files_map = {}

        media_root = Path(settings.MEDIA_ROOT)
        if media_root.exists():
            for file_path in sorted(media_root.rglob("*")):
                if file_path.is_file():
                    rel_path = file_path.relative_to(media_root).as_posix()
                    files_map[rel_path] = {
                        "source": "disk",
                        "data": file_path.read_bytes(),
                        "content_type": storage._guess_mime_type(rel_path),
                    }

        db_count = 0
        for media_obj in MediaFile.objects.all().iterator():
            clean_name = storage._clean_name(media_obj.name)
            files_map[clean_name] = {
                "source": "database",
                "data": bytes(media_obj.data),
                "content_type": media_obj.content_type
                or storage._guess_mime_type(clean_name),
            }
            db_count += 1

        self.stdout.write(
            f"Ditemukan {len(files_map)} file unik "
            f"(termasuk {db_count} entri dari tabel MediaFile)."
        )

        uploaded = 0
        skipped = 0
        failed = 0

        for rel_path, entry in files_map.items():
            if skip_existing and storage.exists(rel_path):
                skipped += 1
                self.stdout.write(f"[SKIP] {rel_path}")
                continue

            if dry_run:
                uploaded += 1
                self.stdout.write(
                    f"[DRY-RUN] {rel_path} ({len(entry['data'])} bytes, {entry['source']})"
                )
                continue

            try:
                storage._upload_to_supabase(
                    rel_path, entry["data"], entry["content_type"]
                )
                uploaded += 1
                self.stdout.write(
                    self.style.SUCCESS(
                        f"[OK] {rel_path} ({len(entry['data'])} bytes, {entry['source']})"
                    )
                )
            except Exception as exc:
                failed += 1
                self.stderr.write(
                    self.style.ERROR(f"[GAGAL] {rel_path}: {exc}")
                )

        summary = (
            f"Selesai. Diunggah: {uploaded}, Dilewati: {skipped}, Gagal: {failed}."
        )
        if failed:
            raise CommandError(summary)
        self.stdout.write(self.style.SUCCESS(summary))
