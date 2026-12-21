import uuid
from typing import Any

from rest_framework import generics, status
from rest_framework.permissions import AllowAny
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer
from rest_framework_simplejwt.tokens import AccessToken
from rest_framework_simplejwt.views import TokenObtainPairView

from accounts.models import User
from accounts.serializers import (
    EvaluationTokenRequestSerializer,
    UserProfileSerializer,
    UserRegistrationSerializer,
)


class RegisterView(generics.CreateAPIView):
    serializer_class = UserRegistrationSerializer
    permission_classes = [AllowAny]


class LoginView(TokenObtainPairView):
    serializer_class = TokenObtainPairSerializer
    permission_classes = [AllowAny]


class ProfileView(generics.RetrieveUpdateAPIView):
    serializer_class = UserProfileSerializer

    def get_object(self) -> User:
        return self.request.user


class EvaluationTokenView(APIView):
    permission_classes = [AllowAny]

    def post(self, request: Request) -> Response:
        serializer = EvaluationTokenRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = self._create_evaluation_user(serializer.validated_data)
        token = AccessToken.for_user(user)
        return Response({"token": str(token)}, status=status.HTTP_200_OK)

    @staticmethod
    def _create_evaluation_user(validated_data: dict[str, Any]) -> User:
        identifier = uuid.uuid4().hex
        user = User(
            username=f"eval_{identifier}",
            email=f"eval-{identifier}@example.invalid",
            diet=validated_data["diet"],
            allergens=validated_data["allergens"],
            city=validated_data["city"],
            budget=validated_data["budget"],
        )
        user.set_unusable_password()
        user.save()
        return user
