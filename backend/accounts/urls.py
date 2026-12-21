from django.urls import path
from rest_framework_simplejwt.views import TokenRefreshView

from accounts.views import EvaluationTokenView, LoginView, ProfileView, RegisterView


urlpatterns = [
    path("auth/register/", RegisterView.as_view(), name="register"),
    path("auth/login/", LoginView.as_view(), name="login"),
    path("auth/refresh/", TokenRefreshView.as_view(), name="token_refresh"),
    path("profile/", ProfileView.as_view(), name="profile"),
    path("eval/token", EvaluationTokenView.as_view(), name="evaluation-token-no-slash"),
    path("eval/token/", EvaluationTokenView.as_view(), name="evaluation-token"),
]
