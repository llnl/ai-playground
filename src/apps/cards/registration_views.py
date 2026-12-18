"""HTTP views for the server-side card registration wizard."""

from typing import Any

from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import ValidationError
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect
from django.utils import timezone
from django.views import View
from django.views.generic import TemplateView

from .models import Cards, RegistrationDraft
from .registration_resources import get_registration_resource
from .registration_steps import StepControls, get_step_handler
from .registration_wizard import (
    STEP_SLUGS,
    STEPS,
    StaleDraftAction,
    can_visit,
    discard_draft,
    earliest_incomplete_step,
    get_draft,
    publish_draft,
    save_draft_step,
    step_navigation,
)


def _draft_identity(request: HttpRequest) -> tuple[int, int]:
    """Parse the optimistic-concurrency token submitted by a wizard form.

    Args:
        request: POST request containing ``draft_id`` and ``draft_revision``
            hidden fields rendered from the same draft snapshot.

    Returns:
        The integer draft primary key and expected revision.

    Raises:
        StaleDraftAction: If either field is absent or is not an integer. A
            malformed token must never fall back to the owner's current draft.
    """
    try:
        return int(request.POST["draft_id"]), int(request.POST["draft_revision"])
    except (KeyError, TypeError, ValueError) as error:
        raise StaleDraftAction from error


def _stale_action_response() -> HttpResponse:
    """Return the common conflict response for a rejected draft snapshot.

    HTTP 409 tells clients that the form was valid as an HTTP request but could
    not be applied to current server state. Callers invoke this response before
    mutation, ensuring stale actions remain non-destructive.
    """
    return HttpResponse(
        "This registration draft changed in another request. Refresh the page and try again.",
        status=409,
    )


def _request_draft(request: HttpRequest) -> RegistrationDraft:
    """Resolve the draft snapshot appropriate for the request method.

    GET requests may acquire the owner's current draft, replacing an expired
    row when necessary. POST requests must identify an existing, unexpired
    owner-scoped snapshot by primary key and revision; they never create or
    replace a draft as a side effect of processing stale form input.

    This is an early request-level check that avoids validating obsolete form
    data. Mutating lifecycle operations still reload and verify the snapshot
    under a row lock to close the race between this lookup and persistence.

    Args:
        request: Authenticated wizard or Review request.

    Returns:
        The current draft for GET, or the exact submitted snapshot for POST.

    Raises:
        StaleDraftAction: If a POST token is malformed or identifies a missing,
            replaced, changed, or expired draft.
    """
    if request.method != "POST":
        return get_draft(request.user)

    draft_id, expected_revision = _draft_identity(request)
    draft = RegistrationDraft.objects.filter(owner=request.user, pk=draft_id).first()
    if draft is None or draft.revision != expected_revision or draft.expires_at <= timezone.now():
        raise StaleDraftAction
    return draft


class RegistrationWizardView(LoginRequiredMixin, TemplateView):
    """Render and validate one registration section at a time."""

    template_name = "cards/registration/step.html"

    def dispatch(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        """Load the user's draft and enforce server-side step routing.

        Unknown or inaccessible steps redirect to the earliest incomplete step.
        The Review slug is handled by its dedicated view. GET requests may
        acquire or replace an expired draft. POST requests must instead name an
        existing, unexpired ID/revision pair; they never create a replacement
        or validate old input against newer state.

        Args:
            request: Current wizard request.
            *args: Positional URL arguments.
            **kwargs: URL values including the requested step slug.

        Returns:
            The normal step response or a redirect to an allowed wizard route.
        """
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        self.step = kwargs["step"]
        try:
            self.draft = _request_draft(request)
        except StaleDraftAction:
            return _stale_action_response()
        if self.step not in STEP_SLUGS:
            return redirect("cards:registration_step", step=earliest_incomplete_step(self.draft))
        if self.step == "review":
            return redirect("cards:registration_review")
        if not can_visit(self.draft, self.step):
            return redirect("cards:registration_step", step=earliest_incomplete_step(self.draft))
        self.handler = get_step_handler(self.step)
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        """Add current controls, navigation state, and headings."""
        context = super().get_context_data(**kwargs)
        controls = kwargs.get(
            "controls",
            self.handler.build_controls(request=self.request, draft=self.draft, bound=False),
        )
        labels = {step.slug: step.label for step in STEPS}
        if self.step == "details" and self.draft.resource_type:
            labels["details"] = f"{self.draft.get_resource_type_display()} Details"
        context.update(
            form=controls.form,
            related_formset=controls.related_formset,
            draft=self.draft,
            step=self.step,
            step_label=labels[self.step],
            navigation=step_navigation(self.draft, self.step),
            step_template=self.handler.template_name,
            has_unsaved_submission=controls.form.is_bound,
        )
        if self.step == "details":
            context["details_template"] = get_registration_resource(self.draft.resource_type).details_template
        return context

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        """Validate, persist, and navigate from the current section.

        Invalid controls re-render without updating the draft. Valid controls
        replace only their section data and mark the section complete. Changing
        resource type clears incompatible profile and related data. Persistence
        reloads and locks the submitted snapshot, then increments its revision;
        a concurrent save returns HTTP 409 instead of losing progress.

        Args:
            request: POST containing section values and navigation intent.
            *args: Positional URL arguments.
            **kwargs: URL values including the current step slug.

        Returns:
            A rendered response with errors, or a redirect after a valid save.
        """
        controls: StepControls = self.handler.build_controls(request=request, draft=self.draft, bound=True)
        if not controls.is_valid():
            return self.render_to_response(self.get_context_data(controls=controls))

        try:
            draft_id, expected_revision = _draft_identity(request)
            self.draft = save_draft_step(
                owner_id=request.user.pk,
                draft_id=draft_id,
                expected_revision=expected_revision,
                step=self.step,
                save_controls=lambda draft: self.handler.save(draft=draft, controls=controls),
            )
        except StaleDraftAction:
            return _stale_action_response()

        target = request.POST.get("target_step")
        if target in STEP_SLUGS and can_visit(self.draft, target):
            if target == "review":
                return redirect("cards:registration_review")
            return redirect("cards:registration_step", step=target)
        current_index = [step.slug for step in STEPS].index(self.step)
        next_step = STEPS[current_index + 1].slug
        if next_step == "review":
            return redirect("cards:registration_review")
        return redirect("cards:registration_step", step=next_step)


class RegistrationReviewView(LoginRequiredMixin, TemplateView):
    """Review a complete draft and create it only after confirmation."""

    template_name = "cards/registration/review.html"

    def dispatch(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        """Load an eligible Review snapshot and enforce completion.

        GET may acquire the owner's current draft. POST requires the exact
        unexpired ID/revision rendered by Review, preventing stale navigation
        and confirmation from acting on later edits or replacement drafts.
        Incomplete snapshots redirect to their earliest required section.
        """
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        try:
            self.draft = _request_draft(request)
        except StaleDraftAction:
            return _stale_action_response()
        incomplete = earliest_incomplete_step(self.draft)
        if incomplete != "review":
            return redirect("cards:registration_step", step=incomplete)
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        """Expose all draft sections and navigation."""
        context = super().get_context_data(**kwargs)
        context.update(
            draft=self.draft,
            navigation=step_navigation(self.draft, "review"),
            profile_review_groups=get_registration_resource(self.draft.resource_type).build_review_groups(self.draft),
            status_label=dict(Cards.Status.choices).get(self.draft.version_data.get("status"), ""),
        )
        return context

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        """Handle review navigation or confirmed aggregate creation.

        Creation requires ``confirm=create``. Validation failures leave the
        draft intact. Confirmation delegates to an atomic lifecycle operation
        that locks the exact reviewed revision, creates the card aggregate, and
        consumes the draft before commit. A competing confirmation receives a
        conflict instead of creating a duplicate card.

        Args:
            request: Review POST containing an edit target or confirmation.
            *args: Positional URL arguments.
            **kwargs: Keyword URL arguments.

        Returns:
            An edit redirect, review response with errors, or card redirect.
        """
        try:
            draft_id, expected_revision = _draft_identity(request)
        except StaleDraftAction:
            return _stale_action_response()
        if self.draft.pk != draft_id or self.draft.revision != expected_revision:
            return _stale_action_response()

        target = request.POST.get("target_step")
        if target in STEP_SLUGS and target != "review":
            return redirect("cards:registration_step", step=target)
        if request.POST.get("confirm") != "create":
            return self.render_to_response(self.get_context_data())
        try:
            card = publish_draft(
                owner_id=request.user.pk,
                draft_id=draft_id,
                expected_revision=expected_revision,
            )
        except StaleDraftAction:
            return _stale_action_response()
        except ValidationError as error:
            return self.render_to_response(self.get_context_data(creation_error=error))
        return redirect(card)


class RegistrationCancelView(LoginRequiredMixin, View):
    """Explicitly discard an authenticated user's displayed draft snapshot."""

    def post(self, request: HttpRequest) -> HttpResponse:
        """Delete only the owner-scoped ID and revision submitted by Cancel.

        A stale Cancel form returns HTTP 409, so it cannot delete a newer edit
        or replacement draft belonging to the same authenticated user.

        Args:
            request: Authenticated POST carrying draft identity hidden fields.

        Returns:
            A directory redirect after deletion, or a conflict response when
            the submitted snapshot is stale, missing, malformed, or expired.
        """
        try:
            draft_id, expected_revision = _draft_identity(request)
            discard_draft(
                owner_id=request.user.pk,
                draft_id=draft_id,
                expected_revision=expected_revision,
            )
        except StaleDraftAction:
            return _stale_action_response()
        return redirect("cards:card_all")
