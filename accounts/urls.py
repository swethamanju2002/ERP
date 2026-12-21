from django.contrib.auth import views as auth
from django.urls import path, reverse_lazy

from . import views
from .forms import LoggedPasswordResetForm

app_name = "accounts"
urlpatterns = [
    path("login/", views.RateLimitedLoginView.as_view(), name="login"),
    path("logout/", auth.LogoutView.as_view(), name="logout"),
    path("password-change/", views.ChangePasswordView.as_view(), name="password_change"),
    path("password-reset/", auth.PasswordResetView.as_view(form_class=LoggedPasswordResetForm, template_name="registration/password_reset_form.html",
                                                          success_url=reverse_lazy("accounts:password_reset_done")), name="password_reset"),
    path("password-reset/sent/", auth.PasswordResetDoneView.as_view(template_name="registration/password_reset_done.html"), name="password_reset_done"),
    path("reset/<uidb64>/<token>/", auth.PasswordResetConfirmView.as_view(template_name="registration/password_reset_confirm.html",
                                                                         success_url=reverse_lazy("accounts:password_reset_complete")), name="password_reset_confirm"),
    path("reset/done/", auth.PasswordResetCompleteView.as_view(template_name="registration/password_reset_complete.html"), name="password_reset_complete"),
    path("profile/", views.profile, name="profile"),
    path("profile/photo/", views.profile_photo, name="profile_photo"),
    path("users/", views.user_list, name="user_list"),
    path("users/new/", views.user_create, name="user_create"),
    path("users/next-code/", views.next_code, name="next_code"),
    path("switch-role/", views.switch_role, name="switch_role"),
    path("users/<int:pk>/delete/", views.user_delete, name="user_delete"),
    path("users/pending/", views.user_pending, name="user_pending"),
    path("users/<int:pk>/approve/", views.user_approve, name="user_approve"),
    path("users/<int:pk>/reject/", views.user_reject, name="user_reject"),
    path("users/<int:pk>/", views.user_edit, name="user_edit"),
    path("users/<int:pk>/reset-password/", views.user_reset_password, name="user_reset_password"),
    path("teams/", views.team_list, name="team_list"),
    path("teams/new/", views.team_form, name="team_create"),
    path("teams/<int:pk>/", views.team_form, name="team_edit"),
]