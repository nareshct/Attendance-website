from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.auth.admin import UserAdmin

User = get_user_model()


class ApexUserAdmin(UserAdmin):
    """Replaces the raw first_name/last_name columns with a single Name column
    resolved the same way as config.views.resolve_identity() — Trainer.name/
    Client.company_name are the real source of truth for those two roles, so
    reading straight from User.first_name/last_name here (as Django's default
    UserAdmin does) would silently show blank/stale data for every trainer and
    client account. User.first_name only carries the name itself for a plain
    admin, which has no separate profile model to read from instead.
    """

    list_display = ('username', 'email', 'name', 'is_staff')

    @admin.display(description='Name')
    def name(self, obj):
        if hasattr(obj, 'trainer'):
            return obj.trainer.name
        if hasattr(obj, 'client'):
            return obj.client.company_name
        return obj.first_name or '—'


admin.site.unregister(User)
admin.site.register(User, ApexUserAdmin)
