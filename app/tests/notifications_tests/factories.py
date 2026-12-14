import factory
from factory.fuzzy import FuzzyChoice

from grandchallenge.notifications.models import Notification
from tests.factories import UserFactory


class NotificationFactory(factory.django.DjangoModelFactory):
    user = factory.SubFactory(UserFactory)
    type = FuzzyChoice(Notification.Type.values)

    class Meta:
        model = Notification
