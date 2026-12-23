from django.urls import path
from accounts.views import (
    ApplicationTokenRefreshView,
    EvaluationTokenView,
    LoginView,
    MCPAccessTokenView,
    ProfileView,
    RegisterView,
)


urlpatterns = [
    path("auth/register/", RegisterView.as_view(), name="register"),
    path("auth/login/", LoginView.as_view(), name="login"),
    path("auth/refresh/", ApplicationTokenRefreshView.as_view(), name="token_refresh"),
    path("auth/mcp-token/", MCPAccessTokenView.as_view(), name="mcp-token"),
    path("profile/", ProfileView.as_view(), name="profile"),
    path("eval/token", EvaluationTokenView.as_view(), name="evaluation-token-no-slash"),
    path("eval/token/", EvaluationTokenView.as_view(), name="evaluation-token"),
]
