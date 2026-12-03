from django.core.cache import cache

from .models import (
    AboutSetting,
    FooterSetting,
    Kategori,
    RunningText,
    UserAdmin,
    UserPengguna,
)
from .cart import get_cart_total_items


def storefront_footer(request):
    shared_context = cache.get("storefront_shared_context_v1")
    if shared_context is None:
        try:
            running_texts = list(
                RunningText.objects.filter(aktif=True).order_by("urutan", "id")
            )
        except Exception:
            running_texts = []

        if not running_texts:
            running_texts = [
                {"teks": "Garansi toko"},
                {"teks": "Siap kirim ke seluruh kota"},
                {"teks": "Unit teruji"},
                {"teks": "Laptop second berkualitas"},
            ]

        shared_context = {
            "footer_categories": list(
                Kategori.objects.filter(aktif=True).only("nama", "slug")[:6]
            ),
            "footer_setting": FooterSetting.objects.prefetch_related(
                "socials", "payments"
            ).first(),
            "about_setting": AboutSetting.objects.first(),
            "running_texts": running_texts,
        }
        cache.set("storefront_shared_context_v1", shared_context, 60)

    account_profile_photo = None
    if request.user.is_authenticated:
        if request.user.is_staff or request.user.is_superuser:
            profile = (
                UserAdmin.objects.filter(username=request.user)
                .only("photo")
                .first()
            )
        else:
            profile = (
                UserPengguna.objects.filter(user=request.user)
                .only("photo")
                .first()
            )
        if profile and profile.photo:
            account_profile_photo = profile.photo

    return {
        **shared_context,
        "cart_total_items": get_cart_total_items(request),
        "account_profile_photo": account_profile_photo,
    }
