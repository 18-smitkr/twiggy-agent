import pytest
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from .models import Conversation, Message


User = get_user_model()


def make_user(username: str) -> User:
    return User.objects.create_user(
        username=username,
        email=f"{username}@example.com",
        password="StrongPassword!42",
    )


@pytest.mark.django_db
def test_conversation_creation_sets_owner_and_timestamps() -> None:
    user = make_user("conversation-owner")

    conversation = Conversation.objects.create(user=user, title="Dinner ideas")

    assert conversation.user == user
    assert conversation.pk is not None
    assert conversation.created_at is not None
    assert conversation.updated_at is not None
    assert conversation.is_archived is False
    assert str(conversation).startswith(f"Conversation {conversation.pk}:")


@pytest.mark.django_db
def test_conversation_ownership_is_required() -> None:
    user = make_user("required-owner")
    conversation = Conversation(user=user, title="Owned conversation")

    conversation.full_clean()

    assert conversation.user_id == user.pk


@pytest.mark.django_db
def test_message_creation_defaults_metadata_to_dict() -> None:
    conversation = Conversation.objects.create(
        user=make_user("message-owner"), title="Message test"
    )

    message = Message.objects.create(
        conversation=conversation,
        role=Message.Role.USER,
        content="Hello",
    )

    assert message.pk is not None
    assert message.metadata == {}
    assert message.created_at is not None
    assert message.conversation == conversation


@pytest.mark.django_db
@pytest.mark.parametrize("role", [Message.Role.USER, Message.Role.ASSISTANT])
def test_valid_message_roles(role: str) -> None:
    conversation = Conversation.objects.create(
        user=make_user(f"role-{role}"), title="Role test"
    )
    message = Message(conversation=conversation, role=role, content="Hello")

    message.full_clean()

    assert message.role == role


@pytest.mark.django_db
def test_invalid_message_role_is_rejected_by_validation_and_database() -> None:
    conversation = Conversation.objects.create(
        user=make_user("invalid-role"), title="Role test"
    )
    message = Message(conversation=conversation, role="system", content="No")

    with pytest.raises(ValidationError):
        message.full_clean()

    with pytest.raises(IntegrityError), transaction.atomic():
        Message.objects.create(conversation=conversation, role="system", content="No")


@pytest.mark.django_db
def test_messages_are_ordered_chronologically_with_stable_tie_breaker() -> None:
    conversation = Conversation.objects.create(
        user=make_user("chronological-owner"), title="History"
    )
    first = Message.objects.create(conversation=conversation, role="user", content="First")
    second = Message.objects.create(
        conversation=conversation, role="assistant", content="Second"
    )
    same_time = first.created_at
    Message.objects.filter(pk__in=(first.pk, second.pk)).update(created_at=same_time)

    assert list(conversation.messages.values_list("id", flat=True)) == [first.pk, second.pk]


@pytest.mark.django_db
def test_deleting_conversation_cascades_to_messages() -> None:
    conversation = Conversation.objects.create(
        user=make_user("cascade-owner"), title="Delete me"
    )
    message = Message.objects.create(
        conversation=conversation, role=Message.Role.USER, content="Hello"
    )

    conversation.delete()

    assert not Message.objects.filter(pk=message.pk).exists()


@pytest.mark.django_db
def test_users_have_isolated_conversation_querysets() -> None:
    first_user = make_user("isolated-first")
    second_user = make_user("isolated-second")
    first = Conversation.objects.create(user=first_user, title="First user's chat")
    second = Conversation.objects.create(user=second_user, title="Second user's chat")
    Conversation.objects.create(user=first_user, title="Another first chat")

    assert set(Conversation.objects.filter(user=first_user).values_list("pk", flat=True)) == {
        first.pk,
        Conversation.objects.get(user=first_user, title="Another first chat").pk,
    }
    assert list(Conversation.objects.filter(user=second_user)) == [second]
    assert not Conversation.objects.filter(user=first_user, pk=second.pk).exists()
