from django.urls import path

from . import views

app_name = "accounts"
urlpatterns = [
    path("login/", views.login_view, name="login"),
    path("verify/", views.verify_2fa, name="verify_2fa"),
    path("2fa/setup/", views.setup_2fa, name="setup_2fa"),
    path("logout/", views.logout_view, name="logout"),
    path("password/", views.ChangePasswordView.as_view(), name="password_change"),
]
