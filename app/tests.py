from datetime import datetime, timedelta
import io
from pathlib import Path
from tempfile import TemporaryDirectory

from django.contrib.auth.models import User
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from unittest.mock import patch

from PIL import Image

from .form_pengguna import formProfile
from .storage import DatabaseMediaStorage
from .models import (
    BannerBeranda,
    BlogPengguna,
    ItemKeranjang,
    ItemPesanan,
    Kategori,
    Keranjang,
    Pesanan,
    Produk,
    UserAdmin,
    UserPengguna,
)


class UploadedFilenameTests(SimpleTestCase):
    def test_profile_photo_accepts_filename_longer_than_100_characters(self):
        image_buffer = io.BytesIO()
        Image.new("RGB", (1, 1)).save(image_buffer, format="PNG")
        filename = f"{'a' * 111}.png"
        uploaded_image = SimpleUploadedFile(
            filename,
            image_buffer.getvalue(),
            content_type="image/png",
        )

        cleaned_image = formProfile.base_fields["photo"].clean(uploaded_image)

        self.assertEqual(len(filename), 115)
        self.assertEqual(cleaned_image.name, filename)
        self.assertEqual(formProfile.base_fields["photo"].max_length, 255)


class MediaCachingTests(SimpleTestCase):
    def test_local_media_response_allows_browser_and_cdn_caching(self):
        image_content = b"test-image-content"
        with TemporaryDirectory() as media_root:
            media_path = Path(media_root) / "banner.jpg"
            media_path.write_bytes(image_content)

            with override_settings(MEDIA_ROOT=media_root):
                response = self.client.get("/media/banner.jpg")
                try:
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(
                        b"".join(response.streaming_content), image_content
                    )
                    self.assertEqual(
                        response["Cache-Control"],
                        "public, max-age=86400, s-maxage=604800, "
                        "stale-while-revalidate=604800",
                    )
                finally:
                    response.close()


class SupabaseStorageTests(SimpleTestCase):
    def test_url_uses_supabase_public_cdn_when_configured(self):
        storage = DatabaseMediaStorage()
        with override_settings(
            SUPABASE_URL="https://example.supabase.co",
            SUPABASE_SERVICE_ROLE_KEY="sb_secret_test",
            SUPABASE_STORAGE_BUCKET="Media",
        ):
            self.assertEqual(
                storage.url("produk/ThinkPad T14.jpg"),
                "https://example.supabase.co/storage/v1/object/public/Media/produk/ThinkPad%20T14.jpg",
            )

    def test_url_falls_back_to_local_media_url_when_unconfigured(self):
        storage = DatabaseMediaStorage()
        with (
            override_settings(
                SUPABASE_URL="",
                SUPABASE_SERVICE_ROLE_KEY="",
                MEDIA_URL="/media/",
            ),
            patch.dict("os.environ", {"SUPABASE_URL": "", "SUPABASE_SERVICE_ROLE_KEY": ""}),
        ):
            self.assertEqual(
                storage.url("produk/ThinkPad.jpg"),
                "/media/produk/ThinkPad.jpg",
            )

    def test_save_uploads_to_supabase_rest_api(self):
        storage = DatabaseMediaStorage()
        uploaded = SimpleUploadedFile(
            "banners/hero.png",
            b"png-bytes",
            content_type="image/png",
        )

        class FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return b'{"Key":"Media/banners/hero.png"}'

        with (
            override_settings(
                SUPABASE_URL="https://example.supabase.co",
                SUPABASE_SERVICE_ROLE_KEY="sb_secret_test",
                SUPABASE_STORAGE_BUCKET="Media",
            ),
            patch("urllib.request.urlopen", return_value=FakeResp()) as mock_urlopen,
        ):
            saved_name = storage._save("banners/hero.png", uploaded)

        self.assertEqual(saved_name, "banners/hero.png")
        req = mock_urlopen.call_args[0][0]
        self.assertEqual(
            req.full_url,
            "https://example.supabase.co/storage/v1/object/Media/banners/hero.png",
        )
        self.assertEqual(req.get_method(), "POST")
        self.assertEqual(req.headers.get("X-upsert"), "true")

    def test_serve_media_redirects_to_supabase_cdn_when_not_on_disk(self):
        with (
            TemporaryDirectory() as media_root,
            override_settings(
                MEDIA_ROOT=media_root,
                SUPABASE_URL="https://example.supabase.co",
                SUPABASE_SERVICE_ROLE_KEY="sb_secret_test",
                SUPABASE_STORAGE_BUCKET="Media",
            ),
            patch.object(DatabaseMediaStorage, "exists", return_value=True),
        ):
            response = self.client.get("/media/banners/hero.png")

        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            response["Location"],
            "https://example.supabase.co/storage/v1/object/public/Media/banners/hero.png",
        )


class BlogDashboardTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="blog-dashboard-user",
            password="Password123!",
        )
        self.published_blog = BlogPengguna.objects.create(
            author=self.user,
            title="Blog terbit",
            slug="blog-terbit",
            summary="Ringkasan blog terbit",
            content="Isi blog terbit",
            published=True,
        )
        self.draft_blog = BlogPengguna.objects.create(
            author=self.user,
            title="Blog draf",
            slug="blog-draf",
            summary="Ringkasan blog draf",
            content="Isi blog draf",
            published=False,
        )
        self.client.force_login(self.user)

    def test_blog_page_filters_drafts_and_keeps_account_totals(self):
        response = self.client.get(
            reverse("app:blog_pengguna"),
            {"status": "draf"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "pengguna/blog_pengguna.html")
        self.assertEqual(response.context["total_blogs"], 2)
        self.assertEqual(response.context["total_published"], 1)
        self.assertEqual(response.context["total_drafts"], 1)
        self.assertEqual(sum(response.context["writing_chart"]["values"]), 2)
        self.assertIn(self.draft_blog, response.context["articles"])
        self.assertNotIn(self.published_blog, response.context["articles"])
        self.assertContains(response, self.draft_blog.title)

    def test_blog_table_shows_readers_status_and_available_actions(self):
        BlogPengguna.objects.filter(pk=self.published_blog.pk).update(views=2)

        response = self.client.get(reverse("app:blog_pengguna"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.context["readers_chart"],
            {
                "labels": ["Blog terbit", "Blog draf"],
                "values": [2, 0],
            },
        )
        self.assertContains(response, "Pembaca per Blog")
        self.assertContains(response, 'id="blog-readers-chart"')
        self.assertContains(response, "Total Pembaca")
        self.assertContains(response, "Jumlah pembaca menghitung berapa kali blog dibuka.")
        self.assertContains(response, "2 pembaca")
        self.assertContains(response, "Dipublikasikan")
        self.assertContains(response, "Belum terbit")
        self.assertContains(
            response,
            f'href="{reverse("blog_pengguna_detail", args=[self.published_blog.slug])}"',
        )
        self.assertNotContains(
            response,
            f'href="{reverse("blog_pengguna_detail", args=[self.draft_blog.slug])}"',
        )
        self.assertContains(response, "Lihat blog")
        self.assertContains(response, "Edit")
        self.assertContains(response, "Hapus")

    def test_writing_chart_groups_blogs_by_local_creation_date(self):
        first_date = timezone.localdate() - timedelta(days=4)
        second_date = timezone.localdate() - timedelta(days=1)
        BlogPengguna.objects.create(
            author=self.user,
            title="Blog tambahan",
            slug="blog-tambahan",
            summary="Ringkasan tambahan",
            content="Isi blog tambahan",
        )

        for blog, day in (
            (self.published_blog, first_date),
            (self.draft_blog, second_date),
        ):
            created_at = timezone.make_aware(
                datetime.combine(day, datetime.min.time())
                + timedelta(hours=12)
            )
            BlogPengguna.objects.filter(pk=blog.pk).update(created_at=created_at)
        BlogPengguna.objects.filter(slug="blog-tambahan").update(
            created_at=timezone.make_aware(
                datetime.combine(first_date, datetime.min.time())
                + timedelta(hours=13)
            )
        )

        response = self.client.get(reverse("app:blog_pengguna"))

        self.assertEqual(
            response.context["writing_chart"],
            {
                "labels": [
                    first_date.strftime("%d/%m/%Y"),
                    second_date.strftime("%d/%m/%Y"),
                ],
                "values": [2, 1],
            },
        )
        self.assertContains(response, '<canvas id="blog-writing-chart"')
        self.assertContains(response, 'type: "line"')


class CustomerPurchaseHistoryTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="history-customer",
            password="Password123!",
        )
        self.other_user = User.objects.create_user(
            username="other-history-customer",
            password="Password123!",
        )
        self.product = Produk.objects.create(
            nama="Laptop Riwayat Uji",
            slug="laptop-riwayat-uji",
            merek="Losari",
            harga=9500000,
            stok=2,
        )
        self.order = Pesanan.objects.create(
            pengguna=self.user,
            status="selesai",
            alamat_pengiriman="Jl. Merdeka No. 1",
            total=9500000,
        )
        ItemPesanan.objects.create(
            pesanan=self.order,
            produk=self.product,
            nama_produk=self.product.nama,
            harga_satuan=self.product.harga,
            jumlah=1,
        )
        self.other_order = Pesanan.objects.create(
            pengguna=self.other_user,
            status="selesai",
            alamat_pengiriman="Jl. Merdeka No. 2",
            total=9500000,
        )
        self.client.force_login(self.user)

    def test_customer_can_view_only_their_purchase_history(self):
        response = self.client.get(reverse("app:pesanan_pengguna"))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "pengguna/pesanan_pengguna.html")
        self.assertContains(response, "Riwayat Belanja")
        self.assertContains(response, self.product.nama)
        self.assertEqual(
            list(response.context["orders"]),
            [self.order],
        )


class StorefrontTests(TestCase):
    def setUp(self):
        cache.clear()
        self.category = Kategori.objects.create(
            nama="Kategori Uji",
            slug="kategori-uji",
            deskripsi="Laptop untuk aktivitas harian.",
        )
        self.product = Produk.objects.create(
            nama="ThinkPad T14",
            slug="thinkpad-t14",
            kategori=self.category,
            merek="Lenovo",
            harga=7500000,
            stok=3,
            spesifikasi={"RAM": "16 GB", "Penyimpanan": "512 GB SSD"},
        )

    def test_home_displays_active_product(self):
        response = self.client.get(reverse("home"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "ThinkPad T14")

    def test_home_does_not_create_empty_guest_cart(self):
        response = self.client.get(reverse("home"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(Keranjang.objects.count(), 0)
        self.assertEqual(response.context["cart_total_items"], 0)

    def test_home_counts_existing_guest_cart_items(self):
        session = self.client.session
        session["test_session"] = True
        session.save()
        cart = Keranjang.objects.create(session_key=session.session_key)
        ItemKeranjang.objects.create(
            keranjang=cart,
            produk=self.product,
            jumlah=2,
        )

        response = self.client.get(reverse("home"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["cart_total_items"], 2)

    def test_account_menu_uses_uploaded_user_profile_photo(self):
        user = User.objects.create_user(
            username="photo-user",
            password="Password123!",
        )
        profile = UserPengguna.objects.create(
            user=user,
            telp="08123456789",
            photo="img_profile/anggota/photo-user.png",
        )
        self.client.force_login(user)

        response = self.client.get(reverse("home"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.context["account_profile_photo"].name,
            profile.photo.name,
        )
        self.assertContains(response, f'src="{profile.photo.url}"', count=2)

    def test_account_menu_uses_uploaded_admin_profile_photo(self):
        admin = User.objects.create_user(
            username="photo-admin",
            password="Password123!",
            is_staff=True,
        )
        profile = UserAdmin.objects.create(
            username=admin,
            telp="08123456789",
            gender="Laki-laki",
            photo="img_profile/admin/photo-admin.png",
        )
        self.client.force_login(admin)

        response = self.client.get(reverse("home"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.context["account_profile_photo"].name,
            profile.photo.name,
        )
        self.assertContains(response, f'src="{profile.photo.url}"', count=2)

    def test_category_filter_and_product_detail(self):
        response = self.client.get(
            reverse("home"), {"kategori": self.category.slug}
        )
        detail = self.client.get(
            reverse("app:product_detail", args=[self.product.slug])
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, "16 GB")

    def test_shop_formats_prices_without_template_error(self):
        response = self.client.get(reverse("shop"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Rp7.500.000")

    def test_discount_calculates_final_price(self):
        self.product.diskon_persen = 10
        self.product.full_clean()
        self.product.save()

        self.assertEqual(self.product.harga_diskon, 6750000)
        self.assertEqual(self.product.harga_aktif, 6750000)

    def test_active_discount_must_be_at_least_ten_percent(self):
        self.product.diskon_persen = 5

        with self.assertRaises(ValidationError):
            self.product.full_clean()


class AuthenticationFlowTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="pengguna",
            email="pengguna@example.com",
            password="Password123!",
        )

    def test_login_redirects_to_storefront_home(self):
        response = self.client.post(
            reverse("app:login"),
            {"email": "pengguna@example.com", "password": "Password123!"},
        )

        self.assertRedirects(response, f"{reverse('home')}?welcome=1")
        self.assertTrue(response.wsgi_request.user.is_authenticated)

    def test_login_returns_to_safe_requested_page(self):
        target = reverse("article_list")
        response = self.client.post(
            reverse("app:login"),
            {
                "email": "pengguna@example.com",
                "password": "Password123!",
                "next": target,
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, target)

    def test_login_rejects_external_next_url(self):
        response = self.client.post(
            reverse("app:login"),
            {
                "email": "pengguna@example.com",
                "password": "Password123!",
                "next": "https://example.com/",
            },
        )

        self.assertRedirects(response, f"{reverse('home')}?welcome=1")

    def test_register_logs_user_in_and_redirects_to_storefront_home(self):
        response = self.client.post(
            reverse("app:register"),
            {
                "username": "pengguna-baru",
                "first_name": "Pengguna Baru",
                "email": "baru@example.com",
                "password": "Password123!",
                "password_confirmation": "Password123!",
            },
        )

        self.assertRedirects(response, f"{reverse('home')}?welcome=1")
        self.assertTrue(response.wsgi_request.user.is_authenticated)
        self.assertEqual(response.wsgi_request.user.email, "baru@example.com")

    def test_authenticated_home_prepares_welcome_splash_for_reload(self):
        self.client.force_login(self.user)

        response = self.client.get(reverse("home"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'class="login-welcome-screen is-armed"')

    def test_anonymous_home_does_not_render_reload_welcome_splash(self):
        response = self.client.get(reverse("home"))

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "loginWelcomeScreen")


class StorefrontContentAccessGateTests(TestCase):
    def assert_login_gate(self, response, path):
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'class="content-gated-page"')
        self.assertContains(response, 'class="content-login-gate"')
        self.assertContains(
            response,
            f"{reverse('app:login')}?next={path}",
        )

    def test_guest_can_open_article_page_with_blurred_login_gate(self):
        with (
            patch("app.views.Artikel.objects.filter") as article_query,
            patch("app.views.KategoriArtikel.objects.filter", return_value=[]),
        ):
            article_query.return_value.select_related.return_value.order_by.return_value = []
            path = reverse("article_list")
            response = self.client.get(path)

        self.assert_login_gate(response, path)

    def test_guest_can_open_blog_page_with_blurred_login_gate(self):
        with patch("app.views.BlogPengguna.objects.filter") as blog_query:
            blog_query.return_value.select_related.return_value.order_by.return_value = []
            path = reverse("blog_pengguna_list")
            response = self.client.get(path)

        self.assert_login_gate(response, path)

    def test_guest_can_open_testimonials_page_without_login_gate(self):
        with patch("app.views.Testimoni.objects.filter") as testimonial_query:
            testimonial_query.return_value.select_related.return_value = []
            path = reverse("testimonials")
            response = self.client.get(path)

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'class="content-gated-page"')
        self.assertContains(response, 'Login untuk memberi ulasan')
        self.assertContains(response, "<h2>Menu</h2>")
        self.assertContains(response, f'<a href="{reverse("blog_pengguna_list")}">Blog</a>')
        self.assertContains(response, f'<a href="{reverse("about")}">Tentang</a>')


class BannerManagerPerformanceTests(TestCase):
    def setUp(self):
        cache.clear()
        self.admin = User.objects.create_user(
            username="admin-banner",
            password="Password123!",
            is_staff=True,
        )
        self.banner = BannerBeranda.objects.create(
            judul="Banner Uji",
            gambar="banners/banner-uji.jpg",
            urutan=4,
        )
        self.client.force_login(self.admin)

    def test_reading_banner_pages_does_not_normalize_orders(self):
        with patch("app.views.normalize_banner_orders") as normalize_orders:
            list_response = self.client.get(reverse("app:banner_manager"))
            form_response = self.client.get(
                reverse("app:banner_manager_edit", args=[self.banner.pk])
            )

        self.assertEqual(list_response.status_code, 200)
        self.assertEqual(form_response.status_code, 200)
        normalize_orders.assert_not_called()

        self.banner.refresh_from_db()
        self.assertEqual(self.banner.urutan, 4)

    def test_regular_user_cannot_open_admin_dashboard(self):
        self.client.force_login(self.user)

        response = self.client.get(reverse("app:dashboard"))

        self.assertRedirects(response, reverse("app:profile_pengguna"))
