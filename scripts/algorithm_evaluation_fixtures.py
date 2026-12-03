import hashlib
import secrets

from django.conf import settings
from django.contrib.auth import get_user_model
from django.utils.timezone import now

from grandchallenge.algorithms.models import (
    Algorithm,
    AlgorithmImage,
    AlgorithmInterface,
)
from grandchallenge.archives.models import Archive, ArchiveItem
from grandchallenge.cases.models import Image, ImageFile
from grandchallenge.challenges.models import Challenge
from grandchallenge.components.models import (
    ComponentInterface,
    ComponentInterfaceValue,
)
from grandchallenge.core.fixtures import create_uploaded_image
from grandchallenge.evaluation.models import Method, Phase
from grandchallenge.evaluation.utils import SubmissionKindChoices
from grandchallenge.invoices.models import Invoice
from grandchallenge.workstations.models import Workstation
from scripts.development_fixtures import _uploaded_image_file


def run():
    print("👷 Creating Algorithm Evaluation Fixtures")

    users = _get_users()
    inputs = _get_inputs()
    outputs = _get_outputs()
    challenge_count = Challenge.objects.count()
    archive = _create_archive(
        creator=users["demo"], interfaces=inputs, suffix=challenge_count
    )
    _create_challenge(
        creator=users["demo"],
        participant=users["demop"],
        archive=archive,
        suffix=challenge_count,
        inputs=inputs,
        outputs=outputs,
    )
    _create_algorithm(
        creator=users["demop"],
        inputs=inputs,
        outputs=outputs,
        suffix=f"Image {challenge_count}",
    )


def _get_users():
    users = get_user_model().objects.filter(username__in=["demo", "demop"])
    return {u.username: u for u in users}


def _get_inputs():
    return ComponentInterface.objects.filter(
        slug__in=["generic-medical-image"]
    )


def _get_outputs():
    return ComponentInterface.objects.filter(
        slug__in=["generic-medical-image", "results-json-file"]
    )


def _create_archive(*, creator, interfaces, suffix, items=5):
    a = Archive.objects.create(
        title=f"Algorithm Evaluation {suffix} Test Set",
        logo=create_uploaded_image(),
        workstation=Workstation.objects.get(
            slug=settings.DEFAULT_WORKSTATION_SLUG
        ),
    )
    a.add_editor(creator)

    for n in range(items):
        ai = ArchiveItem.objects.create(archive=a, title=f"Test Item {n}")
        for interface in interfaces:
            v = ComponentInterfaceValue.objects.create(interface=interface)

            im = Image.objects.create(
                name=f"Test Image {n}", width=10, height=10
            )
            im_file = ImageFile.objects.create(image=im)

            with _uploaded_image_file() as f:
                im_file.file.save(f"test_image_{n}.mha", f)
                im_file.save()

            v.image = im
            v.save()

            ai.values.add(v)

    return a


def _create_challenge(
    *, creator, participant, archive, suffix, inputs, outputs
):
    c = Challenge.objects.create(
        short_name=f"algorithm-evaluation-{suffix}",
        creator=creator,
        hidden=False,
        logo=create_uploaded_image(),
    )
    c.add_participant(participant)

    Invoice.objects.create(
        challenge=c,
        support_reservation_euros=0,
        capacity_reservation_euros=10,
        payment_status=Invoice.PaymentStatusChoices.PAID,
        billing_address="Geert Grooteplein Zuid 10, 6525 GA Nijmegen",
        contact_email="invoices@example.org",
        contact_name="Jane Doe",
        paid_on=now(),
        vat_number="NL12345678",
    )

    p = Phase.objects.create(
        challenge=c, title="Phase 1", algorithm_time_limit=300
    )
    interface = AlgorithmInterface.objects.create(
        inputs=inputs, outputs=outputs
    )
    p.algorithm_interfaces.set([interface])

    p.title = "Algorithm Evaluation"
    p.submission_kind = SubmissionKindChoices.ALGORITHM
    p.archive = archive
    p.score_jsonpath = "score"
    p.submissions_limit_per_user_per_period = 10
    p.save()

    Method.objects.create(
        creator=creator,
        phase=p,
        image_sha256=_get_random_sha256(),
        import_status=Method.ImportStatusChoices.COMPLETED,
        is_manifest_valid=True,
        is_in_registry=True,
        is_desired_version=True,
    )

    return c


def _create_algorithm(*, creator, inputs, outputs, suffix):
    algorithm = Algorithm.objects.create(
        title=f"Test Algorithm Evaluation {suffix}",
        logo=create_uploaded_image(),
    )
    interface = AlgorithmInterface.objects.create(
        inputs=inputs, outputs=outputs
    )
    algorithm.interfaces.set([interface])
    algorithm.add_editor(creator)

    AlgorithmImage.objects.create(
        creator=creator,
        algorithm=algorithm,
        image_sha256=_get_random_sha256(),
        import_status=AlgorithmImage.ImportStatusChoices.COMPLETED,
        is_manifest_valid=True,
        is_in_registry=True,
        is_desired_version=True,
    )


def _get_random_sha256():
    return f"sha256:{hashlib.sha256(secrets.token_bytes(32)).hexdigest()}"
