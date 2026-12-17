from django.urls import path

from grandchallenge.challenges.views import (
    ChallengeBudgetEstimateCreate,
    ChallengeBudgetEstimateDetail,
    ChallengeCostOverview,
    ChallengeList,
    ChallengeRequestBudgetCalculator,
    ChallengeRequestBudgetUpdate,
    ChallengeRequestCreate,
    ChallengeRequestDetail,
    ChallengeRequestList,
    ChallengeRequestProcess,
    ChallengeRequestSubmit,
    ChallengeRequestUpdate,
    UsersChallengeList,
)

app_name = "challenges"

urlpatterns = [
    path("", ChallengeList.as_view(), name="list"),
    path("mine/", UsersChallengeList.as_view(), name="users-list"),
    path("requests/", ChallengeRequestList.as_view(), name="requests-list"),
    path(
        "requests/create/",
        ChallengeRequestCreate.as_view(),
        name="requests-create",
    ),
    path(
        "requests/<pk>/",
        ChallengeRequestDetail.as_view(),
        name="requests-detail",
    ),
    path(
        "requests/<pk>/update/status/submit/",
        ChallengeRequestSubmit.as_view(),
        name="requests-submit",
    ),
    path(
        "requests/<pk>/update/status/accept-reject/",
        ChallengeRequestProcess.as_view(),
        name="requests-process",
    ),
    path(
        "requests/<pk>/update/",
        ChallengeRequestUpdate.as_view(),
        name="requests-update",
    ),
    path(
        "requests/<pk>/update/budget/",
        ChallengeRequestBudgetUpdate.as_view(),
        name="requests-budget-update",
    ),
    path(
        "requests/<pk>/estimates/create/",
        ChallengeBudgetEstimateCreate.as_view(),
        name="requests-budget-estimate-create",
    ),
    path(
        "requests/estimates/<uuid:pk>/",
        ChallengeBudgetEstimateDetail.as_view(),
        name="budget-estimates-detail",
    ),
    path(
        "budget-calculator/",
        ChallengeRequestBudgetCalculator.as_view(),
        name="requests-budget-calculator",
    ),
    path(
        "costs/",
        ChallengeCostOverview.as_view(),
        name="cost-overview",
    ),
]
